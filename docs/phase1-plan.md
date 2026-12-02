# CopepodAI: Phase 1 (v0) Plan

> Historical: written when this code lived in `LenzLab/CopepodAI` under `app/` as the `copepod` package. It is now Mendel (`mendel` package/CLI, `.mendel/` instead of `.copepod/`); paths below are as originally planned.

Status: BUILT 2026-12-01 (M0–M5 done; code in `app/`, see `app/README.md`).
Parent doc: [spec.md](spec.md) (§7, the workbench).

## Goal

A proof of concept of the workbench: a local web app where the researcher and an
agent (Claude Code) work in the **same live Jupyter notebooks**. Either of them
can edit and run cells, and each sees the other's changes in about a second.

- Left: list of notebooks in the project.
- Right: the open notebook, editable and runnable Jupyter-style.
- An API + CLI that makes it easy for an agent to read, write, run and show cells.

## Decisions

| Topic | Decision | Why |
|---|---|---|
| Server language | Python (FastAPI + uvicorn) | Relatable to the science community; Jupyter's libraries are native Python |
| Frontend | Plain HTML/JS/CSS, no build step; vendored CodeMirror + markdown/highlight libs | Keeps the project Python-shaped and easy to contribute to |
| Packaging | `uv` project in `app/` of this repo | Lives next to the data it's dogfooded on |
| Deployment | Local, single user, binds 127.0.0.1, no auth, no container | Simplest thing that works; multi-user/container later |
| Jupyter reuse | Reuse kernel protocol + ipykernel, jupyter_client, nbformat. Skip the JupyterLab frontend and jupyter_server | Reuse the engine, own the UI (the UI *is* the product) |
| Agent interface | Shared filesystem + REST + a `copepod` CLI. No MCP in v0 | Claude Code already edits files and runs shell commands; MCP can wrap the same REST later |
| File format | Plain `.ipynb` | Standard; Claude Code edits it natively. Jupytext pairing later |
| Transport | WebSocket (browser ↔ server), REST (agent ↔ server) | Edits flow both ways |

## Architecture

```
 browser ──websocket──┐
                      ▼
 agent ──REST/CLI──► server: in-memory notebook model ──autosave──► .ipynb on disk
                      ▲            │                                     │
                      │            └── kernels (one ipykernel per open notebook)
 agent edits file ────┴──── watcher ◄───────────────────────────────────┘
```

**The server owns open notebooks.** Each open notebook has an in-memory model
(nbformat, with cell ids) and a version number. Every change, whoever makes it,
is an operation on that model, which is then broadcast to all connected tabs and
autosaved to disk (debounced, atomic temp-file + rename).

**Direct file edits are merged per cell.** The watcher (watchfiles) sees a
change to an `.ipynb`, ignores the server's own writes (content hash), and diffs
the file against the model by cell id:
- Cell changed on disk only → take the disk version.
- Cell changed on disk *and* has unsaved edits in the browser → keep the
  browser version, show a "the agent changed this cell (view / take theirs)"
  notice. The researcher's typing is never overwritten.
- Added/removed/reordered cells → applied from disk.
- Half-written or invalid JSON → keep the last good model, retry shortly.

Agents are encouraged to use the API/CLI (no merge needed), but editing the file
directly must also work.

**Kernels.** One ipykernel per open notebook via `jupyter_client`'s
`AsyncKernelManager`. An execution queue per kernel. Outputs stream to the
browser as they arrive and are written into the model. The researcher and the
agent share the kernel, so variables defined by one are visible to the other.
v0 uses the Python env the app runs in (ipykernel installed there).

## Layout

```
app/
  pyproject.toml          # uv project, `copepod` console script
  AGENTS.md               # how an agent uses copepod (short; also linked from CLAUDE.md)
  copepod/
    cli.py                # `copepod serve | ls | cat | add-cell | edit-cell | rm-cell | run | show`
    server.py             # FastAPI app: REST routes, websocket, static files
    model.py              # NotebookStore: load/save, ops, versions, autosave
    merge.py              # per-cell merge of external file changes
    watcher.py            # watchfiles loop → merge
    kernels.py            # kernel lifecycle, execution queue, output streaming
    static/
      index.html  app.js  style.css
      vendor/             # codemirror bundle, markdown, highlight, ansi
  tests/                  # pytest: model, merge, kernels, API; one browser smoke test
```

`copepod serve [project_dir]` (default: current dir) lists every `.ipynb` under
the project, skipping hidden dirs, `.ipynb_checkpoints`, and large data dirs
(configurable).

## API sketch (v0)

REST (OpenAPI docs at `/docs`):

```
GET    /api/notebooks                         list
POST   /api/notebooks                         create {path}
GET    /api/notebooks/{path}                  notebook JSON (+ version)
DELETE /api/notebooks/{path}
POST   /api/notebooks/{path}/cells            insert {type, source, index|after}
PATCH  /api/notebooks/{path}/cells/{id}       edit {source?, type?}
DELETE /api/notebooks/{path}/cells/{id}
POST   /api/notebooks/{path}/cells/{id}/move  {index}
POST   /api/notebooks/{path}/cells/{id}/run   run; waits by default, returns outputs
POST   /api/notebooks/{path}/run-all
POST   /api/notebooks/{path}/kernel/interrupt | /kernel/restart
POST   /api/show                              {path, cell?}: researcher's view jumps there
```

The CLI mirrors these. `copepod run` prints text outputs to stdout and saves
images to files, printing their paths so the agent can look at them.

WebSocket messages (browser ↔ server): `open`, `op` (cell edit/insert/delete/
move/type), `run`, `interrupt`, `restart`, and from the server: `snapshot`,
`op` (broadcast), `output`, `status` (busy/idle, execution count), `conflict`,
`show`, `notebooks-changed`.

## Milestones

**M0: Skeleton.** uv project, FastAPI, static page, websocket echo,
`copepod serve` opens the browser.
*Done when:* `uv run copepod serve` starts and the page loads.

**M1: Model + rendering.** NotebookStore, notebook list (+ new notebook),
rendering of markdown, code and outputs (text, stream, ANSI errors, PNG, HTML
tables).
*Done when:* existing real-world notebooks render correctly.

**M2: Editing.** CodeMirror cells, markdown edit/render toggle, add/delete/move,
change type, autosave, Jupyter keyboard model (Shift+Enter, Ctrl+Enter,
Esc/Enter modes, A/B, DD, M/Y).
*Done when:* a notebook edited in the browser saves correctly and reopens
identically.

**M3: Kernels + execution.** Run cell, run all, interrupt, restart, busy/idle
indicator, execution counts, streaming outputs, inline matplotlib, outputs saved
to the `.ipynb`.
*Done when:* a print loop streams live, a matplotlib figure renders inline, and
interrupt stops a `sleep`.

**M4: Agent API + CLI + external merge.** REST routes, CLI, `/show`, watcher
merge with conflict notice, `AGENTS.md`.
*Done when:* a fresh Claude Code session, given only `AGENTS.md`, builds and
runs a notebook while the researcher watches it appear live, and a direct file
edit by the agent merges without losing the researcher's in-progress edit.

**M5: Dogfood.** Researcher + Claude Code build a small QC notebook on the 2015
Week 0 data in this repo together (read counts table + a matplotlib figure).
*Done when:* it's demo-able to the lab.

## Testing

- pytest: model ops, merge cases (each rule above), kernel run/interrupt/restart,
  API round trips.
- One browser smoke test (Playwright): open notebook → edit → run → output
  appears; external file edit → UI updates.

## Not in v0

Comments/asks/feedback loop, provenance stamps and run log, jupytext pairing,
long-running jobs, auth/multi-user, containers, MCP, non-Python kernels,
real-time co-editing of the same cell (Yjs).

## Lessons from the build

- The M4 check (a fresh Claude Code session with only `AGENTS.md`) passed and
  produced `notebooks/2015_week0_qc.ipynb` live. Its main friction was passing
  code through the shell: Claude Code's shell guard blocked `{}` in multi-line
  commands. `--file` fixes most of this; an MCP server (typed tool arguments,
  no shell) is the stronger fix and is the best argument for adding MCP next.
- Outputs are written by the server (always-connected client), so closing the
  browser mid-run loses nothing.
- Kernels use Unix-socket transport (no TCP ports).

## Known shortcuts

- Cell-level merge, not character-level: if both sides edit the same cell, the
  researcher's version wins and the agent's is offered.
- The kernel runs in the app's own environment; picking a per-project env/kernelspec
  comes later.
- HTML outputs are trusted (local, single user).
