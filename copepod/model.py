"""In-memory notebook model shared by the browser, the agent API and the kernels.

The server owns every open notebook. All changes (browser edits, REST calls,
kernel outputs, merged file edits) go through NotebookStore, which bumps a
version, tells listeners, and autosaves to disk atomically.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

import nbformat

SKIP_DIRS = {".git", ".ipynb_checkpoints", "__pycache__", "node_modules", ".venv", "venv", ".copepod"}
SAVE_DELAY = 0.5  # seconds of quiet before an autosave

Listener = Callable[[dict], Awaitable[None] | None]


class NotebookError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def new_cell_id() -> str:
    return uuid.uuid4().hex[:8]


def make_cell(cell_type: str = "code", source: str = "", cell_id: str | None = None) -> dict:
    if cell_type == "code":
        cell = nbformat.v4.new_code_cell(source)
    elif cell_type == "markdown":
        cell = nbformat.v4.new_markdown_cell(source)
    elif cell_type == "raw":
        cell = nbformat.v4.new_raw_cell(source)
    else:
        raise NotebookError(f"unknown cell type: {cell_type}")
    cell["id"] = cell_id or new_cell_id()
    return cell


def set_cell_type(cell: dict, cell_type: str) -> None:
    if cell["cell_type"] == cell_type:
        return
    fresh = make_cell(cell_type, cell.get("source", ""), cell["id"])
    fresh["metadata"] = cell.get("metadata", {})
    cell.clear()
    cell.update(fresh)


def normalize(nb) -> bool:
    """Give every cell an id (nbformat 4.5). Returns True if anything changed."""
    changed = False
    seen: set[str] = set()
    for cell in nb.cells:
        cid = cell.get("id")
        if not cid or cid in seen:
            cell["id"] = new_cell_id()
            changed = True
        seen.add(cell["id"])
        if isinstance(cell.get("source"), list):
            cell["source"] = "".join(cell["source"])
    if nb.nbformat == 4 and nb.nbformat_minor < 5:
        nb.nbformat_minor = 5
        changed = True
    return changed


def cell_signature(cell: dict) -> tuple:
    """What counts as 'this cell changed' for merging."""
    outputs = cell.get("outputs")
    return (
        cell.get("cell_type"),
        cell.get("source", ""),
        json.dumps(outputs, sort_keys=True) if outputs is not None else None,
        cell.get("execution_count"),
    )


def serialize(nb) -> bytes:
    return (nbformat.writes(nb, version=4) + "\n").encode("utf-8")


class Notebook:
    def __init__(self, path: str, nb, disk_hash: str | None):
        self.path = path
        self.nb = nb
        self.version = 0
        # Cells as they were last read from / written to disk, keyed by id; the merge base.
        self.base: dict[str, tuple] = {c["id"]: cell_signature(c) for c in nb.cells}
        self.disk_hash = disk_hash
        self.dirty = False
        self.save_task: asyncio.Task | None = None
        self.conflicts: dict[str, dict] = {}  # cell id -> the agent's version we didn't apply
        self.editing: set[str] = set()  # cell ids a browser currently has focused

    def find(self, cell_id: str) -> tuple[int, dict]:
        for i, c in enumerate(self.nb.cells):
            if c["id"] == cell_id:
                return i, c
        raise NotebookError(f"no cell {cell_id!r} in {self.path}", 404)

    def to_json(self) -> dict:
        return {"path": self.path, "version": self.version, "notebook": self.nb,
                "conflicts": self.conflicts}


class NotebookStore:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.open: dict[str, Notebook] = {}
        self.listeners: list[Listener] = []
        self._own_writes: dict[str, str] = {}  # path -> hash of bytes we wrote

    # ---------- paths ----------
    def resolve(self, path: str) -> Path:
        path = path.strip("/")
        if not path.endswith(".ipynb"):
            raise NotebookError("notebook paths must end in .ipynb")
        full = (self.root / path).resolve()
        if self.root not in full.parents:
            raise NotebookError("path escapes the project directory", 403)
        return full

    def rel(self, full: Path) -> str:
        return full.resolve().relative_to(self.root).as_posix()

    def list(self) -> list[dict]:
        out = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
            for f in sorted(filenames):
                if f.endswith(".ipynb") and not f.startswith("."):
                    full = Path(dirpath) / f
                    out.append({"path": self.rel(full), "mtime": full.stat().st_mtime})
        return out

    # ---------- events ----------
    async def emit(self, event: dict) -> None:
        for fn in list(self.listeners):
            res = fn(event)
            if asyncio.iscoroutine(res):
                await res

    # ---------- load / save ----------
    def get(self, path: str) -> Notebook:
        full = self.resolve(path)
        key = self.rel(full)
        if key in self.open:
            return self.open[key]
        if not full.exists():
            raise NotebookError(f"no notebook at {key}", 404)
        raw = full.read_bytes()
        nb = self._parse(raw, key)
        normalize(nb)
        note = Notebook(key, nb, hashlib.sha256(raw).hexdigest())
        self.open[key] = note
        return note

    def _parse(self, raw: bytes, key: str):
        try:
            return nbformat.reads(raw.decode("utf-8"), as_version=4)
        except Exception as e:  # invalid JSON, bad schema
            raise NotebookError(f"could not read {key}: {e}", 422) from e

    async def create(self, path: str, cells: list[dict] | None = None) -> Notebook:
        full = self.resolve(path)
        if full.exists():
            raise NotebookError(f"{self.rel(full)} already exists", 409)
        full.parent.mkdir(parents=True, exist_ok=True)
        nb = nbformat.v4.new_notebook()
        nb.metadata["kernelspec"] = {"name": "python3", "display_name": "Python 3", "language": "python"}
        nb.metadata["language_info"] = {"name": "python"}
        nb.cells = [make_cell(c.get("cell_type", "code"), c.get("source", "")) for c in (cells or [])] or [make_cell()]
        key = self.rel(full)
        note = Notebook(key, nb, None)
        self.open[key] = note
        self.write_now(note)
        await self.emit({"type": "notebooks"})
        return note

    async def delete(self, path: str) -> None:
        full = self.resolve(path)
        key = self.rel(full)
        if not full.exists() and key not in self.open:
            raise NotebookError(f"no notebook at {key}", 404)
        note = self.open.pop(key, None)
        if note and note.save_task:
            note.save_task.cancel()
        if full.exists():
            full.unlink()
        await self.emit({"type": "deleted", "path": key})
        await self.emit({"type": "notebooks"})

    def write_now(self, note: Notebook) -> None:
        full = self.root / note.path
        data = serialize(note.nb)
        digest = hashlib.sha256(data).hexdigest()
        tmp = full.with_name(f".{full.name}.copepod-tmp")
        tmp.write_bytes(data)
        os.replace(tmp, full)
        note.disk_hash = digest
        note.base = {c["id"]: cell_signature(c) for c in note.nb.cells}
        note.dirty = False
        self._own_writes[note.path] = digest

    def schedule_save(self, note: Notebook) -> None:
        note.dirty = True
        if note.save_task and not note.save_task.done():
            note.save_task.cancel()

        async def later():
            try:
                await asyncio.sleep(SAVE_DELAY)
                if note.path in self.open and note.dirty:
                    self.write_now(note)
                    await self.emit({"type": "saved", "path": note.path, "version": note.version})
            except asyncio.CancelledError:
                pass

        note.save_task = asyncio.get_running_loop().create_task(later())

    async def flush(self, note: Notebook) -> None:
        if note.save_task and not note.save_task.done():
            note.save_task.cancel()
        if note.dirty:
            self.write_now(note)
            await self.emit({"type": "saved", "path": note.path, "version": note.version})

    async def flush_all(self) -> None:
        for note in list(self.open.values()):
            await self.flush(note)

    # ---------- operations ----------
    async def apply(self, path: str, op: dict, origin: str | None = None, save: bool = True) -> dict:
        """Apply one operation. Returns the op as broadcast (with ids filled in)."""
        note = self.get(path)
        kind = op.get("kind")
        cells = note.nb.cells
        op = dict(op)

        if kind == "insert":
            spec = op.get("cell") or {}
            cell = make_cell(spec.get("cell_type", "code"), spec.get("source", ""), spec.get("id"))
            if any(c["id"] == cell["id"] for c in cells):
                raise NotebookError(f"cell id {cell['id']} already exists", 409)
            index = op.get("index")
            if op.get("after"):
                index = note.find(op["after"])[0] + 1
            elif op.get("before"):
                index = note.find(op["before"])[0]
            if index is None or index > len(cells):
                index = len(cells)
            cells.insert(max(0, index), cell)
            op.update(cell=cell, index=max(0, index))
        elif kind == "update":
            _, cell = note.find(op["id"])
            if "cell_type" in op and op["cell_type"]:
                set_cell_type(cell, op["cell_type"])
            if "source" in op and op["source"] is not None:
                cell["source"] = op["source"]
            note.conflicts.pop(op["id"], None)
            op = {"kind": "update", "id": op["id"], "cell": cell}
        elif kind == "delete":
            i, _ = note.find(op["id"])
            del cells[i]
            note.conflicts.pop(op["id"], None)
            if not cells:  # a notebook always has at least one cell, like Jupyter
                cells.append(make_cell())
                await self._broadcast(note, {"kind": "insert", "cell": cells[0], "index": 0}, None)
        elif kind == "move":
            i, cell = note.find(op["id"])
            del cells[i]
            index = max(0, min(int(op["index"]), len(cells)))
            cells.insert(index, cell)
            op["index"] = index
        elif kind == "outputs":
            _, cell = note.find(op["id"])
            if cell["cell_type"] != "code":
                raise NotebookError("only code cells have outputs")
            if "outputs" in op:
                cell["outputs"] = [nbformat.from_dict(o) for o in op["outputs"]]
            if "execution_count" in op:
                cell["execution_count"] = op["execution_count"]
            op = {"kind": "outputs", "id": op["id"], "outputs": cell["outputs"],
                  "execution_count": cell.get("execution_count")}
        elif kind == "clear_outputs":
            for cell in cells:
                if cell["cell_type"] == "code":
                    cell["outputs"] = []
                    cell["execution_count"] = None
        else:
            raise NotebookError(f"unknown op kind: {kind!r}")

        await self._broadcast(note, op, origin)
        if save:
            self.schedule_save(note)
        return op

    async def _broadcast(self, note: Notebook, op: dict, origin: str | None) -> None:
        note.version += 1
        await self.emit({"type": "op", "path": note.path, "version": note.version, "op": op, "origin": origin})

    async def resolve_conflict(self, path: str, cell_id: str, take: str) -> None:
        note = self.get(path)
        theirs = note.conflicts.pop(cell_id, None)
        if theirs is None:
            raise NotebookError("no conflict on that cell", 404)
        if take == "theirs":
            i, _ = note.find(cell_id)
            note.nb.cells[i] = nbformat.from_dict(theirs)
            await self._broadcast(note, {"kind": "replace_cell", "id": cell_id, "cell": note.nb.cells[i]}, None)
            self.schedule_save(note)
        await self.emit({"type": "conflicts", "path": note.path, "conflicts": note.conflicts})

    # ---------- external file changes ----------
    def is_own_write(self, path: str, data: bytes) -> bool:
        return self._own_writes.get(path) == hashlib.sha256(data).hexdigest()

    async def external_change(self, full: Path) -> None:
        """Called by the watcher when an .ipynb changed on disk."""
        try:
            key = self.rel(full)
        except ValueError:
            return
        if key not in self.open:
            await self.emit({"type": "notebooks"})
            return
        note = self.open[key]
        if not full.exists():
            return  # deleted underneath us; keep the in-memory copy, it will be re-saved on next edit
        data = full.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest == note.disk_hash or self.is_own_write(key, data):
            return
        try:
            disk_nb = nbformat.reads(data.decode("utf-8"), as_version=4)
        except Exception:
            return  # half-written; the next event will bring the finished file
        normalize(disk_nb)
        merged, conflicts, taken = merge(note, disk_nb)
        note.nb = merged
        note.disk_hash = digest
        note.base = {c["id"]: cell_signature(c) for c in disk_nb.cells}
        # Cells where we kept our version are about to be saved over the disk copy,
        # so our version is the base from now on.
        by_id = {c["id"]: c for c in merged.cells}
        for cid in conflicts:
            note.base[cid] = cell_signature(by_id[cid])
        # Drop conflicts that no longer apply (cell gone, or the disk version is now in use).
        for cid in list(note.conflicts):
            if cid not in by_id or cid in taken:
                note.conflicts.pop(cid, None)
        note.conflicts.update(conflicts)
        note.version += 1
        await self.emit({"type": "snapshot", **note.to_json()})
        # If the merge kept anything of ours, the file on disk is now behind: save.
        if [cell_signature(c) for c in merged.cells] != [cell_signature(c) for c in disk_nb.cells]:
            self.schedule_save(note)
        else:
            note.dirty = False


def merge(note: Notebook, disk_nb) -> tuple[Any, dict[str, dict], set[str]]:
    """Three-way, per-cell merge of a file edited on disk into the live model.

    base = cells as last synced with disk, ours = live model, theirs = disk.
    - changed only on disk           -> take disk
    - changed only here              -> keep ours
    - changed in both (and differ)   -> keep ours, record theirs as a conflict
    - source changed on disk while the researcher has that cell focused
                                     -> same as above: their typing is never overwritten
    - order and deletions follow disk; cells created here since the last sync
      (not in base, not on disk) are kept after their previous neighbour.
    """
    base = note.base
    ours = {c["id"]: c for c in note.nb.cells}
    conflicts: dict[str, dict] = {}
    taken: set[str] = set()  # cells whose disk version we adopted
    out = []
    for theirs in disk_nb.cells:
        cid = theirs["id"]
        mine = ours.get(cid)
        if mine is None:
            if cid in base:
                continue  # we deleted it here since the last sync; keep it deleted
            out.append(theirs)  # new on disk
            taken.add(cid)
            continue
        b = base.get(cid)
        s_mine, s_theirs = cell_signature(mine), cell_signature(theirs)
        being_typed = cid in note.editing and mine.get("source") != theirs.get("source")
        if s_mine == s_theirs or s_theirs == b:
            out.append(mine)
        elif s_mine == b and not being_typed:
            out.append(theirs)
            taken.add(cid)
        else:
            out.append(mine)
            conflicts[cid] = copy.deepcopy(dict(theirs))

    # Cells we created locally that disk doesn't know about yet.
    placed = {c["id"] for c in out}
    order = [c["id"] for c in note.nb.cells]
    for i, cid in enumerate(order):
        if cid in placed or cid in base:
            continue
        prev = next((order[j] for j in range(i - 1, -1, -1) if order[j] in placed), None)
        idx = 0 if prev is None else next(k for k, c in enumerate(out) if c["id"] == prev) + 1
        out.insert(idx, ours[cid])
        placed.add(cid)

    merged = copy.deepcopy(disk_nb)
    merged.cells = out or [make_cell()]
    merged.metadata = note.nb.metadata if note.nb.metadata else disk_nb.metadata
    return merged, conflicts, taken
