"""Dataset cards: Markdown files under `datasets/` that say where data came from.

A card is any `*.md` under `datasets/` whose YAML front matter has `mendel: dataset`.
Its `files:` entries (relative paths/globs, absolute paths/globs, or URLs) say which
data it describes; a `dataset.md` without `files:` describes everything in its folder.
See docs/datasets-spec.md. This module has no server dependency: the CLI uses it
directly, and the server wraps it for the browser.
"""

from __future__ import annotations

import csv
import datetime as dt
import fnmatch
import glob
import hashlib
import io
import json
import os
import re
import subprocess
from pathlib import Path

import yaml

DATASETS_DIR = "datasets"
LARGE_BYTES = 15 * 1024 * 1024          # at or above this (whole dataset), ask the researcher where to store it
HASH_MAX_BYTES = 1024 * 1024 * 1024     # don't hash files bigger than this
STATUSES = ("requested", "fetching", "available", "failed", "withdrawn", "todo")
KINDS = ("provided", "external", "derived")
STORAGE = ("repo", "local", "linked", "on-demand")
DATA_EXT = {".csv", ".tsv", ".txt", ".xlsx", ".xls", ".parquet", ".feather", ".json", ".jsonl", ".geojson",
            ".nc", ".nc4", ".h5", ".hdf5", ".hdf", ".zarr", ".mat", ".rds", ".rdata", ".sav", ".dta",
            ".fasta", ".fa", ".fastq", ".fq", ".gz", ".bam", ".sam", ".vcf", ".bed", ".gff", ".gtf",
            ".tif", ".tiff", ".shp", ".gpkg", ".xml", ".sqlite", ".db", ".npy", ".npz", ".pkl", ".pickle"}
ADOPT_DIRS = ("data", "raw", "input", "inputs", DATASETS_DIR)
SKIP_DIRS = {".git", ".ipynb_checkpoints", "__pycache__", "node_modules", ".venv", "venv", ".mendel"}
GITIGNORE_MARK = "# managed by mendel datasets (storage: local)"
FRONT = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)(.*)\Z", re.S)
URL = re.compile(r"^[a-z][a-z0-9+.\-]*://", re.I)
LITERAL = re.compile(r"""(?<![A-Za-z0-9_])[rbfRBF]?(["'])([^"'\n]{1,400})\1""")


class DatasetError(Exception):
    pass


# ---------- small helpers ----------
def now_iso() -> str:
    return dt.datetime.now().astimezone().replace(microsecond=0).isoformat()


def slugify(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s or "dataset"


def human(n: int | None) -> str:
    if n is None:
        return "?"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def is_data_file(p: Path) -> bool:
    return p.suffix.lower() in DATA_EXT and not p.name.startswith(".")


def researcher(root: Path) -> str | None:
    """Who the researcher is: .mendel/config.toml `researcher`, else `git config user.name`."""
    cfg = root / ".mendel" / "config.toml"
    if cfg.exists():
        import tomllib
        try:
            name = tomllib.loads(cfg.read_text(encoding="utf-8")).get("researcher")
            if name:
                return str(name)
        except Exception:
            pass
    try:
        out = subprocess.run(["git", "config", "user.name"], cwd=root, capture_output=True, text=True, timeout=5)
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def set_researcher(root: Path, name: str) -> None:
    cfg = root / ".mendel" / "config.toml"
    cfg.parent.mkdir(exist_ok=True)
    lines = cfg.read_text(encoding="utf-8").splitlines() if cfg.exists() else []
    lines = [l for l in lines if not re.match(r"\s*researcher\s*=", l)]
    lines.insert(0, f"researcher = {json.dumps(name)}")
    cfg.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------- reading / writing cards ----------
def split_card(text: str) -> tuple[dict | None, str]:
    m = FRONT.match(text.lstrip("﻿"))
    if not m:
        return None, text
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as e:
        raise DatasetError(f"bad YAML front matter: {e}")
    return (meta if isinstance(meta, dict) else None), m.group(2)


def _plain(v):
    """YAML gives datetimes for unquoted timestamps; keep everything JSON-friendly."""
    if isinstance(v, (dt.datetime, dt.date)):
        return v.isoformat()
    if isinstance(v, dict):
        return {str(k): _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    return v


def dump_card(meta: dict, body: str) -> str:
    front = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True, width=100)
    return f"---\n{front}---\n\n{body.lstrip(chr(10))}"


def read_card(path: Path) -> tuple[dict, str] | None:
    try:
        meta, body = split_card(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None
    if not meta or meta.get("mendel") != "dataset":
        return None
    return _plain(meta), body


# ---------- resolving files ----------
def _entries(meta: dict) -> list[dict]:
    files = meta.get("files")
    if not isinstance(files, list):
        return []
    out = []
    for f in files:
        if isinstance(f, str):
            out.append({"path": f})
        elif isinstance(f, dict) and f.get("path"):
            out.append(f)
    return out


def _glob(pattern: str) -> list[Path]:
    if any(c in pattern for c in "*?["):
        return [Path(p) for p in sorted(glob.glob(pattern, recursive=True))]
    p = Path(pattern)
    return [p] if p.exists() else []


def _expand(paths: list[Path]) -> list[Path]:
    out = []
    for p in paths:
        if p.is_dir():
            for dirpath, dirnames, filenames in os.walk(p):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
                out += [Path(dirpath) / f for f in sorted(filenames) if not f.startswith(".")]
        elif p.is_file():
            out.append(p)
    return out


def resolve_files(card: Path, meta: dict, card_dirs: set[Path]) -> tuple[list[Path], list[str], list[str]]:
    """-> (existing local files, remote URLs, entries that matched nothing)."""
    base = card.parent
    entries = _entries(meta)
    if "files" not in meta and card.name == "dataset.md":
        found = []
        for dirpath, dirnames, filenames in os.walk(base):
            d = Path(dirpath)
            dirnames[:] = sorted(x for x in dirnames if x not in SKIP_DIRS and not x.startswith(".")
                                 and (d / x).resolve() not in card_dirs)
            found += [d / f for f in sorted(filenames)
                      if not f.startswith(".") and not (d / f).samefile(card) and not _is_card(d / f)]
        return [p.resolve() for p in found], [], []
    local, remote, missing = [], [], []
    for e in entries:
        pat = str(e["path"]).strip()
        if URL.match(pat) and not pat.lower().startswith("file://"):
            remote.append(pat)
            continue
        pat = os.path.expanduser(pat.removeprefix("file://"))
        full = pat if os.path.isabs(pat) else str(base / pat)
        hits = _expand(_glob(full))
        if hits:
            local += [h.resolve() for h in hits if not h.samefile(card)]
        else:
            missing.append(pat)
    return sorted(set(local)), remote, missing


def _is_card(p: Path) -> bool:
    if p.suffix.lower() != ".md":
        return False
    try:
        with p.open(encoding="utf-8") as f:
            head = f.read(4096)
    except (OSError, UnicodeDecodeError):
        return False
    return head.lstrip("﻿").startswith("---") and re.search(r"^mendel:\s*dataset\s*$", head, re.M) is not None


# ---------- the project's datasets ----------
def _rel(root: Path, p: Path) -> str:
    try:
        return p.resolve().relative_to(root).as_posix()
    except ValueError:
        return str(p)


def problems_of(meta: dict, card: Path, files: list[Path], missing: list[str], total: int,
                check_sums: bool = False) -> list[str]:
    out = []
    status = meta.get("status")
    for k in ("id", "title", "status", "kind", "storage", "added_by", "added_at"):
        if not meta.get(k):
            out.append(f"missing {k}")
    src = meta.get("source") if isinstance(meta.get("source"), dict) else {}
    if not src.get("type"):
        out.append("missing source.type")
    if status and status not in STATUSES:
        out.append(f"unknown status {status!r} (use {', '.join(STATUSES)})")
    if meta.get("kind") and meta["kind"] not in KINDS:
        out.append(f"unknown kind {meta['kind']!r} (use {', '.join(KINDS)})")
    if meta.get("storage") and meta["storage"] not in STORAGE:
        out.append(f"unknown storage {meta['storage']!r} (use {', '.join(STORAGE)})")
    if meta.get("kind") == "external" and not (src.get("url") or src.get("citation")):
        out.append("external data needs source.url or source.citation")
    if meta.get("kind") == "derived" and not meta.get("derived_from"):
        out.append("derived data needs derived_from")
    if status == "available":
        if not meta.get("accessed_at"):
            out.append("missing accessed_at")
        if "files" not in meta and not files:
            out.append("missing files")
    if status in ("requested", "fetching") and files:
        out.append(f"files are here but status is still {status}: finish the card "
                   "(mendel datasets set ID status=available accessed_at=now ...)")
    if status == "todo":
        out.append("TODO: induct this dataset (fill in source, added_by, added_at)")
    for m in missing:
        out.append(f"file not found: {m}")
    if total >= LARGE_BYTES and meta.get("storage") in (None, "", "repo") and not meta.get("storage_confirmed"):
        out.append(f"{human(total)} stored in the repo: confirm with the researcher (then set storage_confirmed: true)")
    inv = meta.get("inventory") if isinstance(meta.get("inventory"), dict) else {}
    sums = inv.get("sha256") if isinstance(inv.get("sha256"), dict) else {}
    if sums:
        have = {_key(card, f): f for f in files}
        for k in sums:
            if k not in have:
                out.append(f"file in inventory is gone: {k}")
        if check_sums:
            for k, f in have.items():
                if k in sums and f.stat().st_size <= HASH_MAX_BYTES and sha256(f) != sums[k]:
                    out.append(f"checksum changed: {k}")
    return out


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def find_cards(root: Path) -> list[Path]:
    base = root / DATASETS_DIR
    if not base.is_dir():
        return []
    out = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        out += [Path(dirpath) / f for f in sorted(filenames) if f.endswith(".md") and _is_card(Path(dirpath) / f)]
    return out


def scan(root: Path, check_sums: bool = False) -> dict:
    """All cards with their files and problems, plus data files nobody describes."""
    root = root.resolve()
    cards = []
    paths = find_cards(root)
    card_dirs = {p.parent.resolve() for p in paths if p.name == "dataset.md"}
    covered: set[Path] = set()
    for card in paths:
        try:
            got = read_card(card)
        except DatasetError as e:
            cards.append({"path": _rel(root, card), "id": card.stem, "title": card.stem, "status": "invalid",
                          "meta": {}, "problems": [str(e)], "files": [], "remote": [], "bytes": 0})
            continue
        if not got:
            continue
        meta, _ = got
        files, remote, missing = resolve_files(card, meta, card_dirs)
        covered.update(files)
        total = sum(f.stat().st_size for f in files)
        cards.append({
            "path": _rel(root, card),
            "id": meta.get("id") or (card.parent.name if card.name == "dataset.md" else card.stem),
            "title": meta.get("title") or card.stem,
            "status": meta.get("status") or "?",
            "meta": meta,
            "files": [{"path": _rel(root, f), "bytes": f.stat().st_size} for f in files],
            "remote": remote,
            "bytes": total,
            "problems": problems_of(meta, card, files, missing, total, check_sums),
        })
    ids = {}
    for c in cards:
        ids.setdefault(c["id"], []).append(c["path"])
    for c in cards:
        if len(ids[c["id"]]) > 1:
            c["problems"].append(f"id {c['id']!r} is also used by {', '.join(p for p in ids[c['id']] if p != c['path'])}")
    unregistered = []
    base = root / DATASETS_DIR
    if base.is_dir():
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
            for f in sorted(filenames):
                p = (Path(dirpath) / f).resolve()
                if f.startswith(".") or f.endswith(".md") or p in covered:
                    continue
                unregistered.append(_rel(root, p))
    return {"cards": cards, "unregistered": unregistered, "covered": covered}


def summary(root: Path) -> str | None:
    """One line for the SessionStart hook, or None when there's nothing to do."""
    if not (root / DATASETS_DIR).is_dir():
        return None
    s = scan(root)
    todo = sum(1 for c in s["cards"] if c["status"] == "todo")
    bad = sum(1 for c in s["cards"] if c["status"] != "todo" and c["problems"])
    parts = []
    if bad:
        parts.append(f"{bad} dataset{'s' if bad != 1 else ''} with problems")
    if todo:
        parts.append(f"{todo} to induct")
    if s["unregistered"]:
        n = len(s["unregistered"])
        parts.append(f"{n} unregistered file{'s' if n != 1 else ''} in datasets/")
    return ", ".join(parts) + "; run `mendel datasets check`" if parts else None


def find(root: Path, key: str) -> dict:
    """A card by id or path."""
    s = scan(root)
    key = key.strip("/")
    for c in s["cards"]:
        if key in (c["id"], c["path"], c["path"].removeprefix(DATASETS_DIR + "/")):
            return c
    raise DatasetError(f"no dataset {key!r} (see `mendel datasets ls`)")


def detail(root: Path, key: str) -> dict:
    c = find(root, key)
    _, body = read_card(root / c["path"])
    return {**c, "body": body}


# ---------- preview ----------
def preview(root: Path, rel: str, rows: int = 20) -> dict:
    p = (root / rel).resolve() if not os.path.isabs(rel) else Path(rel)
    if not p.is_file():
        return {"kind": "none", "note": "not a local file"}
    ext = p.suffix.lower()
    size = p.stat().st_size
    try:
        if ext in (".csv", ".tsv", ".txt") or (ext == ".gz" and p.name.lower().endswith((".csv.gz", ".tsv.gz"))):
            opener = (lambda: __import__("gzip").open(p, "rt", encoding="utf-8", errors="replace")) if ext == ".gz" \
                else (lambda: p.open(encoding="utf-8", errors="replace", newline=""))
            with opener() as f:
                head = "".join(line for _, line in zip(range(rows + 1), f))
            if ext == ".txt":
                return {"kind": "text", "text": head}
            delim = "\t" if ".tsv" in p.name.lower() else ","
            try:
                delim = csv.Sniffer().sniff(head[:4096], delimiters=",\t;|").delimiter
            except csv.Error:
                pass
            table = list(csv.reader(io.StringIO(head), delimiter=delim))
            return {"kind": "table", "header": table[0] if table else [], "rows": table[1:rows + 1]}
        if ext in (".json", ".geojson", ".jsonl", ".md", ".xml", ".gff", ".gtf", ".bed", ".vcf", ".fasta", ".fa"):
            with p.open(encoding="utf-8", errors="replace") as f:
                return {"kind": "text", "text": f.read(4000)}
        if ext in (".xlsx", ".xls", ".parquet", ".feather"):
            import pandas as pd
            try:
                df = pd.read_excel(p, nrows=rows) if ext.startswith(".xls") else \
                    (pd.read_parquet(p) if ext == ".parquet" else pd.read_feather(p)).head(rows)
                return {"kind": "table", "header": [str(c) for c in df.columns],
                        "rows": df.astype(str).values.tolist()}
            except Exception as e:  # missing optional reader (openpyxl, pyarrow)
                return {"kind": "none", "note": f"no preview: {type(e).__name__}: {e}"}
    except OSError as e:
        return {"kind": "none", "note": str(e)}
    return {"kind": "none", "note": f"{ext or 'file'}, {human(size)}"}


# ---------- creating cards ----------
CARD_BODY = """## Description
{description}

## Contents
Variables / columns with units, coverage (space, time), resolution, missing-value conventions.
For a folder of files: what each file or naming pattern is.

## Caveats
Known problems, gaps, quality flags.

## Log
- {date} {log}
"""


def new_card(root: Path, ident: str, *, title: str | None = None, kind: str = "external",
             storage: str | None = None, status: str = "requested", source_type: str | None = None,
             source_url: str | None = None, added_by: str | None = None, files: list[str] | None = None,
             at: str | None = None, folder: bool | None = None, description: str = "", log: str = "") -> Path:
    root = root.resolve()
    ident = slugify(ident)
    if any(c["id"] == ident for c in scan(root)["cards"]):
        raise DatasetError(f"a dataset with id {ident!r} already exists")
    if kind not in KINDS:
        raise DatasetError(f"kind must be one of {', '.join(KINDS)}")
    if status not in STATUSES:
        raise DatasetError(f"status must be one of {', '.join(STATUSES)}")
    if storage and storage not in STORAGE:
        raise DatasetError(f"storage must be one of {', '.join(STORAGE)}")
    if at:
        path = (root / at).resolve()
        if path.suffix != ".md":
            path = path / "dataset.md"
    else:
        if folder is None:
            folder = storage in (None, "repo", "local") and status != "todo"
        path = root / DATASETS_DIR / (f"{ident}/dataset.md" if folder else f"{ident}.md")
    if (root / DATASETS_DIR).resolve() not in path.parents:
        raise DatasetError("cards go under datasets/")
    if path.exists():
        raise DatasetError(f"{_rel(root, path)} already exists")
    source = {"type": source_type if source_type is not None else {"external": "url" if source_url else "", "provided": "researcher",
                                      "derived": "notebook"}.get(kind, "")}
    if source_url:
        source["url"] = source_url
    if kind == "external":
        source.update({k: source.get(k, "") for k in ("url", "query", "provider", "version", "citation", "license")})
    source.setdefault("method", "")
    meta = {
        "mendel": "dataset", "id": ident, "title": title or ident.replace("-", " ").capitalize(),
        "status": status, "kind": kind, "storage": storage or "",
        "source": source,
        "added_by": added_by if added_by is not None else (researcher(root) or ""),
        "added_at": now_iso() if status != "todo" else "",
        "accessed_at": "",
    }
    if files is not None or not path.name == "dataset.md":
        meta["files"] = [{"path": f} for f in (files or [])]
    if kind == "derived":
        meta["derived_from"] = []
    meta.update({"sensitivity": "public", "tags": []})
    body = CARD_BODY.format(description=description or "What it is, and why we have it (which question it serves).",
                            date=dt.date.today().isoformat(), log=log or f"card created ({status}).")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_card(meta, body), encoding="utf-8")
    if storage == "local":
        sync_gitignore(root)
    return path


def set_fields(root: Path, key: str, assignments: list[str], sections: dict[str, str] | None = None,
               log: str | None = None) -> list[str]:
    """Update a card without hand-editing YAML: `source.url=...`, `status=available`, `accessed_at=now`.
    Values are parsed as YAML scalars/lists (`tags=[a, b]`); `now` means the current time.
    sections replaces Markdown sections (## Name) of the body; log appends a dated Log line."""
    root = root.resolve()
    c = find(root, key)
    path = root / c["path"]
    meta, body = read_card(path)
    done = []
    for a in assignments:
        if "=" not in a:
            raise DatasetError(f"expected FIELD=VALUE, got {a!r}")
        field, raw = a.split("=", 1)
        field = field.strip()
        if field in ("mendel", "") or field.startswith("inventory"):
            raise DatasetError(f"can't set {field!r}")
        try:
            value = now_iso() if raw.strip() == "now" else (yaml.safe_load(raw) if raw.strip() else "")
        except yaml.YAMLError:
            value = raw
        value = _plain(value)
        if field == "status" and value not in STATUSES:
            raise DatasetError(f"status must be one of {', '.join(STATUSES)}")
        target = meta
        parts = field.split(".")
        for part in parts[:-1]:
            if not isinstance(target.get(part), dict):
                target[part] = {}
            target = target[part]
        target[parts[-1]] = value
        done.append(f"{field} = {value!r}")
    for name, text in (sections or {}).items():
        body = _set_section(body, name, text.strip())
        done.append(f"## {name} updated")
    if log:
        body = _set_section(body, "Log", None, append=f"- {dt.date.today().isoformat()} {log.strip()}")
        done.append("log line added")
    path.write_text(dump_card(meta, body), encoding="utf-8")
    if meta.get("storage") == "local":
        sync_gitignore(root)
    return done


def _set_section(body: str, name: str, text: str | None, append: str | None = None) -> str:
    m = re.search(rf"^## {re.escape(name)}[ \t]*\n(.*?)(?=^## |\Z)", body, re.S | re.M | re.I)
    if not m:
        return body.rstrip("\n") + f"\n\n## {name}\n{text if text is not None else append}\n"
    if append is not None:
        new = m.group(1).rstrip("\n") + "\n" + append + "\n\n"
    else:
        new = text + "\n\n"
    return body[:m.start(1)] + new + body[m.end(1):]


def _key(card: Path, f: Path) -> str:
    """How a file is named in a card's inventory: relative to the card if below it, else absolute."""
    try:
        return f.resolve().relative_to(card.parent.resolve()).as_posix()
    except ValueError:
        return str(f)


def update_card(root: Path, key: str) -> str:
    """Record the card's local files in its `inventory` (count, bytes, sha256). Returns a summary."""
    root = root.resolve()
    c = find(root, key)
    path = root / c["path"]
    meta, body = read_card(path)
    card_dirs = {p.parent.resolve() for p in find_cards(root) if p.name == "dataset.md"}
    files, _, _ = resolve_files(path, meta, card_dirs)
    total = sum(f.stat().st_size for f in files)
    meta["inventory"] = {
        "count": len(files), "bytes": total, "checked_at": now_iso(),
        "sha256": {_key(path, f): sha256(f) for f in files if f.stat().st_size <= HASH_MAX_BYTES},
    }
    path.write_text(dump_card(meta, body), encoding="utf-8")
    if meta.get("storage") == "local":
        sync_gitignore(root)
    return f"{c['id']}: {len(files)} file(s), {human(total)}"


def sync_gitignore(root: Path) -> None:
    """Keep files of `storage: local` datasets out of git via datasets/.gitignore (a managed block)."""
    s = scan(root)
    base = (root / DATASETS_DIR).resolve()
    lines = sorted({"/" + Path(f["path"]).relative_to(DATASETS_DIR).as_posix()
                    for c in s["cards"] if c["meta"].get("storage") == "local"
                    for f in c["files"] if (root / f["path"]).resolve().is_relative_to(base)})
    gi = base / ".gitignore"
    text = gi.read_text(encoding="utf-8") if gi.exists() else ""
    keep = text.split(GITIGNORE_MARK)[0].rstrip("\n")
    block = "\n".join([GITIGNORE_MARK, *lines]) if lines else ""
    new = "\n\n".join(x for x in (keep, block) if x) + ("\n" if keep or block else "")
    if new != text:
        if new:
            base.mkdir(exist_ok=True)
            gi.write_text(new, encoding="utf-8")
        elif gi.exists():
            gi.unlink()


# ---------- data used without a card ----------
def referenced_files(root: Path, source: str, notebook: str | None = None) -> list[Path]:
    """Existing data files whose paths appear as string literals in code (a heuristic)."""
    root = root.resolve()
    bases = [root]  # kernels run in the project root; the notebook's folder is a fallback
    if notebook:
        bases.append((root / notebook).parent)
    out = []
    for m in LITERAL.finditer(source):
        s = m.group(2).strip()
        if URL.match(s) or "{" in s:
            continue
        p = Path(os.path.expanduser(s))
        if not is_data_file(p):
            continue
        for b in ([Path("/")] if p.is_absolute() else bases):
            full = (b / p).resolve() if not p.is_absolute() else p.resolve()
            if full.is_file():
                out.append(full)
                break
    return sorted(set(out))


def uncarded(root: Path, source: str, notebook: str | None = None, covered: set[Path] | None = None) -> list[Path]:
    refs = referenced_files(root, source, notebook)
    if not refs:
        return []
    covered = scan(root)["covered"] if covered is None else covered
    return [r for r in refs if r not in covered]


def record_todo(root: Path, file: Path, notebook: str | None = None, cell: str | None = None) -> Path:
    """A stub card (status: todo) for data a notebook used without a card."""
    root = root.resolve()
    ident = slugify(file.stem)
    taken = {c["id"] for c in scan(root)["cards"]}
    base, n = ident, 2
    while ident in taken:
        ident, n = f"{base}-{n}", n + 1
    rel_to_card = os.path.relpath(file, root / DATASETS_DIR)
    inside = (root / DATASETS_DIR).resolve() in file.parents
    where = f"{notebook} (cell {cell})" if notebook and cell else (notebook or "a notebook")
    return new_card(root, ident, title=file.name, kind="provided", status="todo",
                    storage="repo" if inside else "linked", source_type="", added_by="",
                    files=[Path(rel_to_card).as_posix()], folder=False,
                    description=f"Used in {where} before it had a card. Ask the researcher where it came from.",
                    log=f"TODO recorded: {_rel(root, file)} was read in {where} without a dataset card.")


def check_notebooks(root: Path) -> list[dict]:
    """Data read by notebooks without a card: [{notebook, cell, file}]."""
    root = root.resolve()
    covered = scan(root)["covered"]
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for f in sorted(filenames):
            if not f.endswith(".ipynb"):
                continue
            nbp = Path(dirpath) / f
            rel = _rel(root, nbp)
            try:
                cells = json.loads(nbp.read_text(encoding="utf-8")).get("cells", [])
            except Exception:
                continue
            for c in cells:
                if c.get("cell_type") != "code":
                    continue
                src = c.get("source", "")
                src = "".join(src) if isinstance(src, list) else src
                for p in uncarded(root, src, rel, covered):
                    out.append({"notebook": rel, "cell": c.get("id"), "file": _rel(root, p)})
    return out


# ---------- adopting data already in a project ----------
def adopt(root: Path, paths: list[str] | None = None) -> list[Path]:
    """Draft TODO cards for data files already in common data folders (or the given paths).
    One card per folder of files; nothing is moved."""
    root = root.resolve()
    covered = scan(root)["covered"]
    targets = [root / p for p in paths] if paths else [root / d for d in ADOPT_DIRS]
    groups: dict[Path, list[Path]] = {}
    for t in targets:
        for f in _expand([t]) if t.exists() else []:
            f = f.resolve()
            if f in covered or not is_data_file(f):
                continue
            groups.setdefault(f.parent, []).append(f)
    made = []
    taken = {c["id"] for c in scan(root)["cards"]}
    for folder, files in sorted(groups.items()):
        rel = _rel(root, folder)
        base = slugify(rel.removeprefix(DATASETS_DIR + "/") if rel != DATASETS_DIR else "datasets-loose-files")
        ident, n = base, 2
        while ident in taken:
            ident, n = f"{base}-{n}", n + 1
        taken.add(ident)
        total = sum(f.stat().st_size for f in files)
        inside = (root / DATASETS_DIR).resolve() in folder.parents or folder == (root / DATASETS_DIR).resolve()
        entries = [os.path.relpath(f, root / DATASETS_DIR) for f in files]
        dates = sorted(dt.date.fromtimestamp(f.stat().st_mtime).isoformat() for f in files)
        p = new_card(root, ident, title=f"{rel}/ ({len(files)} file{'s' if len(files) != 1 else ''})",
                     kind="provided", status="todo", storage="repo" if inside else "linked",
                     source_type="", added_by="", files=[Path(e).as_posix() for e in entries], folder=False,
                     description=f"Drafted by `mendel datasets adopt` for {len(files)} file(s) in `{rel}/` "
                                 f"({human(total)}). Fill in where they came from with the researcher.",
                     log=f"TODO adopted existing files; file dates {dates[0]} to {dates[-1]}.")
        made.append(p)
    return made
