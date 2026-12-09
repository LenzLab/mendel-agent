"""`mendel` command line: start the workbench, and let agents drive it.

Every command except `serve` talks to a running server. The server URL comes
from --url, $MENDEL_URL, or .mendel/server.json in the project (written by
`mendel serve`), searched upward from the current directory.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_PORT = 8765
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


# ---------- server discovery + HTTP ----------
def find_server(explicit: str | None) -> str:
    if explicit:
        return explicit.rstrip("/")
    if os.environ.get("MENDEL_URL"):
        return os.environ["MENDEL_URL"].rstrip("/")
    here = Path.cwd().resolve()
    for d in [here, *here.parents]:
        info = d / ".mendel" / "server.json"
        if info.exists():
            return json.loads(info.read_text())["url"].rstrip("/")
    return f"http://127.0.0.1:{DEFAULT_PORT}"


_ROOTS: dict[str, Path | None] = {}


def project_root(url: str) -> Path | None:
    if url not in _ROOTS:
        try:
            _ROOTS[url] = Path(call(url, "GET", "/api/notebooks")["root"])
        except SystemExit:
            _ROOTS[url] = None
    return _ROOTS[url]


def nb_path(url: str, path: str) -> str:
    """Accept paths relative to the cwd or to the project root."""
    root = project_root(url)
    p = Path(path)
    if root and not p.is_absolute():
        cand = (Path.cwd() / p).resolve()
        if root in cand.parents:
            return cand.relative_to(root).as_posix()
    if root and p.is_absolute() and root in p.resolve().parents:
        return p.resolve().relative_to(root).as_posix()
    return path


def call(url: str, method: str, route: str, body: dict | None = None, query: dict | None = None):
    full = url + route
    if query:
        full += "?" + urllib.parse.urlencode(query)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(full, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=3600) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error") or e.reason
        except Exception:
            msg = e.reason
        sys.exit(f"mendel: {msg} (HTTP {e.code})")
    except urllib.error.URLError as e:
        sys.exit(f"mendel: can't reach the workbench at {url} ({e.reason}). Is `mendel serve` running?")


def q(path: str) -> str:
    return urllib.parse.quote(path)


def read_source(arg: str | None, file: str | None = None) -> str:
    """Source from --file, '-' (stdin), or the argument itself."""
    if file:
        return Path(file).read_text()
    if arg is None:
        sys.exit("mendel: give the source as an argument, '-' for stdin, or --file PATH")
    return sys.stdin.read() if arg == "-" else arg


# ---------- printing outputs for agents ----------
# Images and full tracebacks go to files in the project (.mendel/outputs/) rather than into the
# agent's context: the agent can open, grep or view them with its own file tools.
OUTPUTS: Path | None = None  # set per command from the server's project root


def output_dir() -> Path:
    d = OUTPUTS or Path(tempfile.gettempdir()) / "mendel-outputs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def use_project_outputs(url: str) -> None:
    global OUTPUTS
    root = project_root(url)
    if root:
        OUTPUTS = root / ".mendel" / "outputs"


def shown_path(f: Path) -> str:
    """Relative to the cwd when that's shorter (it usually is: the agent works in the project)."""
    try:
        return f.relative_to(Path.cwd()).as_posix()
    except ValueError:
        return str(f)


def text_of(value) -> str:
    return "".join(value) if isinstance(value, list) else str(value)


CELL_LINE = re.compile(r"(?:Cell In\[\d*\]|<ipython-input-[^>]*>), line (\d+)")


def summarize_error(out: dict, stem: str) -> str:
    """One line for the agent: `Name: message (cell line N)`, plus where the full traceback is."""
    tb = "\n".join(ANSI.sub("", x) for x in out.get("traceback", []))
    msg = (out.get("evalue") or "").strip().splitlines()
    line = f"{out.get('ename', 'Error')}: {msg[0][:300] if msg else ''}".rstrip(": ")
    m = CELL_LINE.search(tb)
    if m:
        line += f"  (cell line {m.group(1)})"
    if tb:
        f = output_dir() / f"{stem}-traceback.txt"
        f.write_text(tb + "\n", encoding="utf-8")
        line += f"\n[full traceback: {shown_path(f)}]"
    return line


def format_outputs(outputs: list, stem: str) -> str:
    """stem names saved files: <notebook>-<cell id>, so notebooks and re-runs don't collide."""
    lines = []
    for n, out in enumerate(outputs):
        t = out.get("output_type")
        if t == "stream":
            lines.append(ANSI.sub("", text_of(out.get("text", ""))).rstrip("\n"))
        elif t == "error":
            lines.append(summarize_error(out, stem))
        elif t in ("execute_result", "display_data"):
            data = out.get("data", {})
            saved = False
            for mime, ext in (("image/png", "png"), ("image/jpeg", "jpg")):
                if mime in data:
                    f = output_dir() / f"{stem}-{n}.{ext}"
                    f.write_bytes(base64.b64decode(text_of(data[mime])))
                    lines.append(f"[{mime} saved to {shown_path(f)}]")
                    saved = True
            if "image/svg+xml" in data:
                f = output_dir() / f"{stem}-{n}.svg"
                f.write_text(text_of(data["image/svg+xml"]))
                lines.append(f"[image/svg+xml saved to {shown_path(f)}]")
                saved = True
            if saved:
                continue  # the text/plain twin of a figure is just "<Figure size ...>"
            if "text/plain" in data:
                lines.append(text_of(data["text/plain"]))
            elif "text/html" in data:
                lines.append("[text/html output]")
    return "\n".join(lines)


def file_stem(path: str, cell_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", path.removesuffix(".ipynb")).strip("_") + f"-{cell_id}"


def print_run(result: dict, path: str = "") -> int:
    cid = result.get("cell_id")
    status = result.get("status")
    count = result.get("execution_count")
    print(f"── cell {cid}  {status}" + (f"  [{count}]" if count else ""))
    body = format_outputs(result.get("outputs", []), file_stem(path, cid or "cell"))
    if body:
        print(body)
    if result.get("error"):
        print(f"({result['error']})")
    return 0 if status in ("ok", "queued", "running") else 1


def print_notebook(nb_json: dict, show_outputs: bool) -> None:
    nb = nb_json["notebook"]
    k = nb_json.get("kernel", {})
    print(f"# {nb_json['path']}  ({len(nb['cells'])} cells, kernel: {k.get('status', 'none')})")
    for i, c in enumerate(nb["cells"]):
        count = c.get("execution_count")
        label = f"[{count}]" if c["cell_type"] == "code" and count else ""
        print(f"\n── {i}  {c['id']}  {c['cell_type']} {label}".rstrip())
        print(text_of(c.get("source", "")))
        if show_outputs and c.get("outputs"):
            print("  ⤷ output:")
            for line in format_outputs(c["outputs"], file_stem(nb_json["path"], c["id"])).splitlines():
                print("    " + line)
    if nb_json.get("conflicts"):
        print(f"\nconflicts (researcher kept their version): {', '.join(nb_json['conflicts'])}")


# ---------- commands ----------

IMPORT_LINE = "@.mendel/AGENTS.md"
ALLOW_RULE = "Bash(mendel:*)"
MANAGED_HEADER = "<!-- Managed by `mendel init`: edits here are overwritten on the next init/upgrade. Put project notes in CLAUDE.md. -->\n"
HOOK_CMD = "mendel check-update --hook"


def init_project(root: Path) -> list[str]:
    """Install Mendel's agent files into a project. Safe to re-run (it is also the upgrade path)."""
    from importlib.resources import files

    from .update import installed_version

    done = []
    mdir = root / ".mendel"
    mdir.mkdir(exist_ok=True)
    agents = files("mendel").joinpath("agent/AGENTS.md").read_text(encoding="utf-8")
    (mdir / "AGENTS.md").write_text(
        MANAGED_HEADER + f"<!-- mendel-agent v{installed_version()} -->\n\n" + agents, encoding="utf-8")
    done.append("wrote .mendel/AGENTS.md")
    (mdir / ".gitignore").write_text("server.json\noutputs/\n", encoding="utf-8")

    claude = root / "CLAUDE.md"
    text = claude.read_text(encoding="utf-8") if claude.exists() else ""
    if IMPORT_LINE not in text:
        block = f"## Mendel\nThis project uses the Mendel research agent and workbench:\n{IMPORT_LINE}\n"
        if not text:
            text = f"# Project instructions\n\n{block}"
        else:
            text = text.rstrip("\n") + "\n\n" + block
        claude.write_text(text, encoding="utf-8")
        done.append("added the Mendel import to CLAUDE.md")

    settings = root / ".claude" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8")) if settings.exists() else {}
    allow = data.setdefault("permissions", {}).setdefault("allow", [])
    changed = False
    if ALLOW_RULE not in allow:
        allow.append(ALLOW_RULE)
        changed = True
        done.append(f"pre-approved `{ALLOW_RULE}` in .claude/settings.json")
    # SessionStart hook: its output goes into Claude's context, so the agent tells the
    # researcher about new releases and stale agent files at the start of each session.
    start = data.setdefault("hooks", {}).setdefault("SessionStart", [])
    if not any("mendel check-update" in h.get("command", "") for g in start for h in g.get("hooks", [])):
        start.append({"hooks": [{"type": "command", "command": HOOK_CMD, "timeout": 15}]})
        changed = True
        done.append("added a SessionStart hook that checks for mendel updates (.claude/settings.json)")
    if changed:
        settings.parent.mkdir(exist_ok=True)
        settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return done


def cmd_init(a):
    root = Path(a.dir).resolve()
    if not root.is_dir():
        sys.exit(f"mendel: {root} is not a directory")
    for line in init_project(root):
        print(f"mendel: {line}")
    print("mendel: done. Start the workbench with `mendel serve .`")
    print("mendel: note: Claude Code only applies the pre-approval once you trust this folder. If you\n"
          "        haven't yet, run `claude` here once and accept the \"trust this folder\" prompt.")


def cmd_check_update(a):
    from .update import installed_version, messages

    msgs = messages(force=not a.hook)
    if a.hook:
        # Claude Code adds SessionStart stdout to the agent's context: address the agent.
        if msgs:
            print("[mendel update check] Tell the researcher, and offer to run the commands for them:")
            for m in msgs:
                print(f"- {m}")
        return 0
    for m in msgs:
        print(f"mendel: {m}")
    if not msgs:
        print(f"mendel: {installed_version()} is up to date")
    return 0

def cmd_serve(a):
    import uvicorn
    import webbrowser
    import threading

    from .server import create_app

    root = Path(a.dir).resolve()
    if not root.is_dir():
        sys.exit(f"mendel: {root} is not a directory")
    url = f"http://{a.host}:{a.port}"
    app = create_app(root)
    app.state.url = url
    print(f"mendel: serving notebooks in {root}\nmendel: open {url}  (API docs: {url}/docs)")
    if not a.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=a.host, port=a.port, log_level="warning")


def cmd_ls(a):
    url = find_server(a.url)
    res = call(url, "GET", "/api/notebooks")
    for nb in res["notebooks"]:
        print(nb["path"])
    if not res["notebooks"]:
        print(f"no notebooks yet in {res['root']} (workbench running at {url}; make one with `mendel new NB`)")


def cmd_status(a):
    url = find_server(a.url)
    try:
        with urllib.request.urlopen(url + "/api/notebooks", timeout=5) as r:
            res = json.loads(r.read())
    except (urllib.error.URLError, OSError, ValueError) as e:
        print(f"workbench: not running at {url} ({getattr(e, 'reason', e)})")
        print("start it from the project root with `mendel serve .`")
        return 1
    print(f"workbench: running at {url}")
    print(f"project:   {res['root']}")
    print(f"notebooks: {len(res['notebooks'])}")
    print(f"outputs:   {Path(res['root']) / '.mendel' / 'outputs'}  (saved images and full tracebacks)")
    print("kernels start in the project root; paths in cells are relative to it ($MENDEL_PROJECT_ROOT)")
    return 0


def cmd_cat(a):
    url = find_server(a.url)
    use_project_outputs(url)
    res = call(url, "GET", f"/api/notebooks/{q(nb_path(url, a.notebook))}")
    if a.json:
        print(json.dumps(res["notebook"], indent=1))
    else:
        print_notebook(res, not a.no_outputs)


def cmd_new(a):
    url = find_server(a.url)
    res = call(url, "POST", "/api/notebooks", {"path": nb_path(url, a.notebook)})
    print(f"created {res['path']} (first cell: {res['notebook']['cells'][0]['id']})")
    if a.show:
        call(url, "POST", "/api/show", {"path": res["path"]})


def cmd_add(a):
    url = find_server(a.url)
    use_project_outputs(url)
    path = nb_path(url, a.notebook)
    body = {"cell_type": "markdown" if a.md else "code", "source": read_source(a.source, a.file),
            "after": a.after, "before": a.before, "index": a.index, "run": a.run}
    res = call(url, "POST", f"/api/notebooks/{q(path)}/cells", body)
    print(f"added cell {res['cell']['id']} at index {res['index']}")
    if a.show:
        call(url, "POST", "/api/show", {"path": path, "cell": res["cell"]["id"]})
    if a.run:
        return print_run(res["run"], path)


def cmd_edit(a):
    url = find_server(a.url)
    use_project_outputs(url)
    path = nb_path(url, a.notebook)
    body = {"run": a.run}
    if a.source is not None or a.file:
        body["source"] = read_source(a.source, a.file)
    elif not (a.md or a.code or a.run):
        sys.exit("mendel: give the new source (argument, '-' for stdin, or --file), --md/--code, or --run")
    if a.md:
        body["cell_type"] = "markdown"
    if a.code:
        body["cell_type"] = "code"
    res = call(url, "PATCH", f"/api/notebooks/{q(path)}/cells/{a.cell}", body)
    print(f"updated cell {res['cell']['id']}")
    if a.run:
        return print_run(res["run"], path)


def cmd_rm(a):
    url = find_server(a.url)
    call(url, "DELETE", f"/api/notebooks/{q(nb_path(url, a.notebook))}/cells/{a.cell}")
    print(f"deleted cell {a.cell}")


def cmd_mv(a):
    url = find_server(a.url)
    res = call(url, "POST", f"/api/notebooks/{q(nb_path(url, a.notebook))}/cells/{a.cell}/move", {"index": a.index})
    print(f"moved cell {a.cell} to index {res['index']}")


def cmd_run(a):
    url = find_server(a.url)
    use_project_outputs(url)
    path = nb_path(url, a.notebook)
    res = call(url, "POST", f"/api/notebooks/{q(path)}/run",
               {"cells": a.cells or None, "wait": not a.no_wait, "timeout": a.timeout})
    rc = 0
    for r in res["results"]:
        rc |= print_run(r, path)
    return rc


def cmd_show(a):
    url = find_server(a.url)
    call(url, "POST", "/api/show", {"path": nb_path(url, a.notebook), "cell": a.cell})
    print("shown")


def cmd_kernel(a):
    url = find_server(a.url)
    res = call(url, "POST", f"/api/notebooks/{q(nb_path(url, a.notebook))}/kernel/{a.action}")
    print(f"kernel {a.action}: {res['status']}")


def main(argv=None):
    # Windows consoles/pipes may default to cp1252; cell outputs and our box characters need UTF-8.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog="mendel", description="Mendel: research agent workbench")
    p.add_argument("--url", help="workbench URL (default: discovered from .mendel/server.json)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="install Mendel's agent files into a project (re-run to upgrade)")
    s.add_argument("dir", nargs="?", default=".")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("check-update", help="check for a newer mendel and stale agent files in this project")
    s.add_argument("--hook", action="store_true", help="output for a Claude Code SessionStart hook (silent when current)")
    s.set_defaults(fn=cmd_check_update)

    s = sub.add_parser("serve", help="start the workbench for a project directory")
    s.add_argument("dir", nargs="?", default=".")
    s.add_argument("--port", type=int, default=DEFAULT_PORT)
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(fn=cmd_serve)

    s = sub.add_parser("status", help="is the workbench running? where are the project and its outputs?")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("ls", help="list notebooks")
    s.set_defaults(fn=cmd_ls)

    s = sub.add_parser("cat", help="print a notebook: cell ids, sources, outputs")
    s.add_argument("notebook")
    s.add_argument("--json", action="store_true", help="raw nbformat JSON")
    s.add_argument("--no-outputs", action="store_true")
    s.set_defaults(fn=cmd_cat)

    s = sub.add_parser("new", help="create a notebook")
    s.add_argument("notebook")
    s.add_argument("--show", action="store_true", help="also open it in the researcher's browser")
    s.set_defaults(fn=cmd_new)

    s = sub.add_parser("add", help="add a cell (source as an argument, '-' for stdin, or --file)")
    s.add_argument("notebook")
    s.add_argument("source", nargs="?")
    s.add_argument("--file", metavar="PATH", help="read the cell source from a file")
    s.add_argument("--md", action="store_true", help="markdown cell")
    pos = s.add_mutually_exclusive_group()
    pos.add_argument("--after", metavar="CELL_ID")
    pos.add_argument("--before", metavar="CELL_ID")
    pos.add_argument("--index", type=int)
    s.add_argument("--run", action="store_true", help="run it and print the outputs")
    s.add_argument("--show", action="store_true", help="scroll the researcher's view to it")
    s.set_defaults(fn=cmd_add)

    s = sub.add_parser("edit", help="replace a cell's source (argument, or '-' for stdin)")
    s.add_argument("notebook")
    s.add_argument("cell")
    s.add_argument("source", nargs="?")
    s.add_argument("--file", metavar="PATH", help="read the new source from a file")
    t = s.add_mutually_exclusive_group()
    t.add_argument("--md", action="store_true", help="change to markdown")
    t.add_argument("--code", action="store_true", help="change to code")
    s.add_argument("--run", action="store_true")
    s.set_defaults(fn=cmd_edit)

    s = sub.add_parser("rm", help="delete a cell")
    s.add_argument("notebook")
    s.add_argument("cell")
    s.set_defaults(fn=cmd_rm)

    s = sub.add_parser("mv", help="move a cell to an index")
    s.add_argument("notebook")
    s.add_argument("cell")
    s.add_argument("index", type=int)
    s.set_defaults(fn=cmd_mv)

    s = sub.add_parser("run", help="run cells (default: all code cells) and print outputs")
    s.add_argument("notebook")
    s.add_argument("cells", nargs="*", metavar="CELL_ID")
    s.add_argument("--no-wait", action="store_true")
    s.add_argument("--timeout", type=float, default=600)
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("show", help="jump the researcher's view to a notebook/cell")
    s.add_argument("notebook")
    s.add_argument("cell", nargs="?")
    s.set_defaults(fn=cmd_show)

    for action in ("interrupt", "restart"):
        s = sub.add_parser(action, help=f"{action} the notebook's kernel")
        s.add_argument("notebook")
        s.set_defaults(fn=cmd_kernel, action=action)

    a = p.parse_args(argv)
    if a.cmd != "check-update":
        from .update import notify_on_command
        notify_on_command()
    rc = a.fn(a)
    sys.exit(rc or 0)


if __name__ == "__main__":
    main()
