"""FastAPI app: REST for agents, a websocket for the browser, a watcher for direct file edits."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from watchfiles import Change, awatch

from . import __version__
from . import datasets as ds
from .kernels import KernelPool
from .model import NotebookError, NotebookStore, SKIP_DIRS

STATIC = Path(__file__).parent / "static"


# ---------- request bodies ----------
class CreateBody(BaseModel):
    path: str
    cells: list[dict] | None = None


class CellBody(BaseModel):
    cell_type: str = "code"
    source: str = ""
    index: int | None = None
    after: str | None = None
    before: str | None = None
    run: bool = False
    timeout: float = 600


class EditBody(BaseModel):
    source: str | None = None
    cell_type: str | None = None
    run: bool = False
    timeout: float = 600


class MoveBody(BaseModel):
    index: int


class RunBody(BaseModel):
    cells: list[str] | None = None  # None = all code cells
    wait: bool = True
    timeout: float = 600


class ShowBody(BaseModel):
    path: str | None = None
    cell: str | None = None
    dataset: str | None = None  # a dataset id or card path, instead of a notebook


class ResolveBody(BaseModel):
    take: str  # "theirs" | "mine"


class Hub:
    """Websocket connections. Every store event goes to every browser; they filter by path."""

    def __init__(self):
        self.clients: dict[str, WebSocket] = {}
        self.focus: dict[str, tuple[str, str] | None] = {}  # client -> (path, cell id)

    async def send_all(self, event: dict) -> None:
        text = json.dumps(event, default=str)
        dead = []
        for cid, ws in list(self.clients.items()):
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(cid)
        for cid in dead:
            self.clients.pop(cid, None)


def create_app(root: str | Path) -> FastAPI:
    store = NotebookStore(Path(root))
    kernels = KernelPool(store)
    hub = Hub()
    store.listeners.append(hub.send_all)

    def update_editing(path: str) -> None:
        if path in store.open:
            store.open[path].editing = {f[1] for f in hub.focus.values() if f and f[0] == path}

    async def watch() -> None:
        def wanted(change: Change, p: str) -> bool:
            rel = Path(p).relative_to(store.root).parts if p.startswith(str(store.root)) else ()
            if any(part in SKIP_DIRS or part.startswith(".") for part in rel):
                return False
            return p.endswith(".ipynb") or (bool(rel) and rel[0] == ds.DATASETS_DIR)

        async for changes in awatch(store.root, watch_filter=wanted, debounce=150, step=50):
            if any(not p.endswith(".ipynb") for _c, p in changes):
                await hub.send_all({"type": "datasets"})
            for _change, p in changes:
                if not p.endswith(".ipynb"):
                    continue
                try:
                    await store.external_change(Path(p))
                except Exception as e:  # keep watching no matter what
                    print(f"mendel: watcher error on {p}: {e}")

    async def update_checks():
        # Release checks run here, off the CLI's path: commands only read the cached result.
        from .update import CHECK_EVERY, refresh_if_stale
        while True:
            try:
                await asyncio.to_thread(refresh_if_stale)
            except Exception:
                pass
            await asyncio.sleep(CHECK_EVERY / 4)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        watcher = asyncio.create_task(watch())
        checker = asyncio.create_task(update_checks()) if app.state.url else None
        info = store.root / ".mendel" / "server.json"
        if app.state.url:
            info.parent.mkdir(exist_ok=True)
            info.write_text(json.dumps({"url": app.state.url, "pid": os.getpid()}))
        try:
            yield
        finally:
            watcher.cancel()
            if checker:
                checker.cancel()
            await store.flush_all()
            await kernels.shutdown_all()
            if app.state.url and info.exists():
                info.unlink()

    app = FastAPI(title="Mendel workbench", version=__version__, lifespan=lifespan,
                  description="Live Jupyter notebooks shared by a researcher (browser) and an agent (this API).")
    app.state.url = None
    app.state.store, app.state.kernels = store, kernels

    @app.exception_handler(ds.DatasetError)
    async def ds_error(_req: Request, exc: ds.DatasetError):
        return JSONResponse({"error": str(exc)}, status_code=404 if str(exc).startswith("no dataset") else 400)

    @app.exception_handler(NotebookError)
    async def nb_error(_req: Request, exc: NotebookError):
        return JSONResponse({"error": str(exc)}, status_code=exc.status)

    @app.middleware("http")
    async def no_cache_static(request: Request, call_next):
        resp = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    def nb_payload(path: str) -> dict:
        note = store.get(path)
        return {**note.to_json(), "kernel": kernels.state(note.path)}

    async def run_and_wait(path: str, cell_ids: list[str], wait: bool, timeout: float) -> list[dict]:
        session = kernels.get(path)
        futs = [await session.execute(cid) for cid in cell_ids]
        if not wait:
            return [{"cell_id": c, "status": "queued"} for c in cell_ids]
        done, _ = await asyncio.wait([asyncio.ensure_future(asyncio.shield(f)) for f in futs], timeout=timeout)
        results = []
        for cid, f in zip(cell_ids, futs):
            results.append(f.result() if f.done() else {"cell_id": cid, "status": "running",
                                                         "note": "still running; GET the notebook later"})
        return results

    async def dataset_todos(path: str, cell: dict) -> list[dict]:
        """Data a code cell reads that has no dataset card: record a TODO card for each (warn, never refuse)."""
        if cell.get("cell_type") != "code":
            return []

        def work():
            out = []
            src = cell.get("source", "")
            for f in ds.uncarded(store.root, "".join(src) if isinstance(src, list) else src, path):
                card = ds.record_todo(store.root, f, path, cell.get("id"))
                out.append({"file": ds._rel(store.root, f), "todo": ds._rel(store.root, card)})
            return out
        try:
            todos = await asyncio.to_thread(work)
        except Exception as e:  # a heuristic: never break the cell edit over it
            print(f"mendel: dataset check failed: {e}")
            return []
        if todos:
            await hub.send_all({"type": "datasets"})
        return todos

    # ---------- REST: datasets ----------
    @app.get("/api/datasets", summary="List dataset cards, their problems, and unregistered files")
    async def list_datasets():
        s = await asyncio.to_thread(ds.scan, store.root)
        return {"root": str(store.root), "cards": s["cards"], "unregistered": s["unregistered"]}

    @app.get("/api/datasets/{key:path}/preview", summary="Preview a file of a dataset (first rows / text)")
    async def preview_dataset(key: str, file: str | None = None):
        c = await asyncio.to_thread(ds.find, store.root, key)
        names = [f["path"] for f in c["files"]]
        if file is None:
            file = names[0] if names else None
        if file is None or file not in names:
            return {"kind": "none", "note": "no local file to preview"}
        return {"file": file, **(await asyncio.to_thread(ds.preview, store.root, file))}

    @app.get("/api/datasets/{key:path}", summary="One dataset card: front matter, Markdown body, files, problems")
    async def get_dataset(key: str):
        return await asyncio.to_thread(ds.detail, store.root, key)

    # ---------- REST: notebooks ----------
    @app.get("/api/notebooks", summary="List notebooks in the project")
    async def list_notebooks():
        return {"root": str(store.root), "notebooks": store.list()}

    @app.post("/api/notebooks", summary="Create a notebook", status_code=201)
    async def create_notebook(body: CreateBody):
        note = await store.create(body.path, body.cells)
        return nb_payload(note.path)

    @app.post("/api/show", summary="Jump the researcher's view to a notebook (and cell)")
    async def show(body: ShowBody):
        if body.dataset:
            c = await asyncio.to_thread(ds.find, store.root, body.dataset)
            await hub.send_all({"type": "show_dataset", "path": c["path"]})
            return {"ok": True}
        if not body.path:
            raise NotebookError("give a notebook path or a dataset")
        note = store.get(body.path)
        if body.cell:
            note.find(body.cell)
        await store.emit({"type": "show", "path": note.path, "cell": body.cell})
        return {"ok": True}

    # Cell routes come before the bare notebook routes: paths contain slashes.
    @app.post("/api/notebooks/{path:path}/cells", summary="Insert a cell (optionally run it)", status_code=201)
    async def insert_cell(path: str, body: CellBody):
        note = store.get(path)
        cells = note.nb.cells
        append = body.index is None and not body.after and not body.before
        trailing_blank = bool(cells) and not cells[-1].get("source", "").strip() and not cells[-1].get("outputs")
        blank_starter = append and trailing_blank and len(cells) == 1 and cells[0]["id"] not in note.editing
        index = body.index
        if append and trailing_blank:
            # Jupyter leaves an empty cell at the bottom after Shift+Enter. Appending goes above it,
            # so the blank stays last instead of ending up between the agent's cells.
            index = len(cells) - 1
        op = await store.apply(path, {"kind": "insert", "index": index, "after": body.after,
                                      "before": body.before,
                                      "cell": {"cell_type": body.cell_type, "source": body.source}})
        if blank_starter:
            # A fresh notebook's blank starter cell: the agent's first cell replaces it.
            await store.apply(path, {"kind": "delete", "id": cells[-1]["id"]})
            op["index"] = 0
        note = store.get(path)
        await store.flush(note)
        out = {"cell": op["cell"], "index": op["index"], "dataset_todos": await dataset_todos(note.path, op["cell"])}
        if body.run:
            out["run"] = (await run_and_wait(path, [op["cell"]["id"]], True, body.timeout))[0]
        return out

    @app.patch("/api/notebooks/{path:path}/cells/{cell_id}", summary="Edit a cell (optionally run it)")
    async def edit_cell(path: str, cell_id: str, body: EditBody):
        note = store.get(path)
        _, cell = note.find(cell_id)
        if body.source is not None and cell_id in note.editing and body.source != cell.get("source"):
            # Never overwrite the researcher's typing: offer the agent's version instead.
            proposal = dict(cell, source=body.source)
            if body.cell_type:
                proposal["cell_type"] = body.cell_type
            note.conflicts[cell_id] = proposal
            await store.emit({"type": "conflicts", "path": note.path, "conflicts": note.conflicts})
            raise NotebookError("the researcher is editing this cell right now; your version was "
                                "offered to them as a suggestion (or add a new cell instead)", 409)
        op = await store.apply(path, {"kind": "update", "id": cell_id, "source": body.source,
                                      "cell_type": body.cell_type})
        await store.flush(store.get(path))
        out = {"cell": op["cell"]}
        if body.source is not None:
            out["dataset_todos"] = await dataset_todos(store.get(path).path, op["cell"])
        if body.run:
            out["run"] = (await run_and_wait(path, [cell_id], True, body.timeout))[0]
        return out

    @app.delete("/api/notebooks/{path:path}/cells/{cell_id}", summary="Delete a cell")
    async def delete_cell(path: str, cell_id: str):
        await store.apply(path, {"kind": "delete", "id": cell_id})
        await store.flush(store.get(path))
        return {"ok": True}

    @app.post("/api/notebooks/{path:path}/cells/{cell_id}/move", summary="Move a cell to an index")
    async def move_cell(path: str, cell_id: str, body: MoveBody):
        op = await store.apply(path, {"kind": "move", "id": cell_id, "index": body.index})
        await store.flush(store.get(path))
        return {"index": op["index"]}

    @app.post("/api/notebooks/{path:path}/cells/{cell_id}/run", summary="Run one cell; waits and returns its outputs")
    async def run_cell(path: str, cell_id: str, wait: bool = True, timeout: float = 600):
        return (await run_and_wait(path, [cell_id], wait, timeout))[0]

    @app.post("/api/notebooks/{path:path}/run", summary="Run several cells, or all code cells")
    async def run_cells(path: str, body: RunBody = Body(default_factory=RunBody)):
        note = store.get(path)
        ids = body.cells or [c["id"] for c in note.nb.cells if c["cell_type"] == "code"]
        return {"results": await run_and_wait(path, ids, body.wait, body.timeout)}

    @app.post("/api/notebooks/{path:path}/kernel/interrupt", summary="Interrupt the running cell")
    async def interrupt(path: str):
        await kernels.get(path).interrupt()
        return kernels.state(store.get(path).path)

    @app.post("/api/notebooks/{path:path}/kernel/restart", summary="Restart the kernel (variables are lost)")
    async def restart(path: str):
        await kernels.get(path).restart()
        return kernels.state(store.get(path).path)

    @app.post("/api/notebooks/{path:path}/conflicts/{cell_id}", summary="Resolve a cell conflict")
    async def resolve(path: str, cell_id: str, body: ResolveBody):
        await store.resolve_conflict(path, cell_id, body.take)
        return {"ok": True}

    @app.get("/api/notebooks/{path:path}", summary="Get a notebook (nbformat JSON + kernel state)")
    async def get_notebook(path: str):
        return nb_payload(path)

    @app.delete("/api/notebooks/{path:path}", summary="Delete a notebook")
    async def delete_notebook(path: str):
        key = store.rel(store.resolve(path))
        await kernels.drop(key)
        await store.delete(path)
        return {"ok": True}

    # ---------- websocket (browser) ----------
    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        await ws.accept()
        client = uuid.uuid4().hex[:8]
        hub.clients[client] = ws
        await ws.send_text(json.dumps({"type": "hello", "client": client}))

        async def reply(event: dict):
            await ws.send_text(json.dumps(event, default=str))

        try:
            while True:
                msg = json.loads(await ws.receive_text())
                t, path = msg.get("type"), msg.get("path")
                try:
                    if t == "open":
                        await reply({"type": "snapshot", **nb_payload(path)})
                    elif t == "op":
                        await store.apply(path, msg["op"], origin=client)
                    elif t == "run":
                        session = kernels.get(path)
                        for cid in msg.get("ids", []):
                            await session.execute(cid)
                    elif t == "interrupt":
                        await kernels.get(path).interrupt()
                    elif t == "restart":
                        await kernels.get(path).restart()
                    elif t == "focus":
                        key = store.get(path).path
                        hub.focus[client] = (key, msg["id"]) if msg.get("id") else None
                        update_editing(key)
                    elif t == "resolve":
                        await store.resolve_conflict(path, msg["id"], msg["take"])
                    elif t == "create":
                        note = await store.create(path)
                        await reply({"type": "created", "path": note.path})
                    elif t == "delete":
                        key = store.rel(store.resolve(path))
                        await kernels.drop(key)
                        await store.delete(path)
                    elif t == "save":
                        await store.flush(store.get(path))
                    else:
                        await reply({"type": "error", "message": f"unknown message type {t!r}"})
                except NotebookError as e:
                    await reply({"type": "error", "message": str(e), "path": path})
        except WebSocketDisconnect:
            pass
        finally:
            hub.clients.pop(client, None)
            f = hub.focus.pop(client, None)
            if f:
                update_editing(f[0])

    # ---------- project files ----------
    @app.get("/files/{path:path}", summary="A file from the project (e.g. an HTML report to show in an IFrame)")
    async def project_file(path: str):
        full = (store.root / path).resolve()
        if store.root not in full.parents:
            raise NotebookError("path escapes the project directory", 403)
        if not full.is_file():
            raise NotebookError(f"no file {path}", 404)
        return FileResponse(full)

    # ---------- static UI ----------
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(STATIC / "index.html")

    return app
