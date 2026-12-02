# copepod: the CopepodAI workbench (v0)

A local web app where a researcher and an AI agent work in the **same live
Jupyter notebooks**. The agent adds and runs cells through a CLI/REST API; the
researcher sees them appear within a second and can edit and run cells too,
Jupyter-style. Plan and design notes: [`docs/phase1-plan.md`](../docs/phase1-plan.md).

## Run it

Needs [uv](https://docs.astral.sh/uv/). From the repo root:

```bash
uv run --project app copepod serve .      # opens http://127.0.0.1:8765
```

Every `.ipynb` under the folder you serve appears in the sidebar (hidden
folders and `.ipynb_checkpoints` are skipped). Kernels run in the app's own
Python environment, which includes pandas and matplotlib.

## For agents

See [`AGENTS.md`](AGENTS.md). In short: `copepod add NB 'code' --run`,
`copepod cat NB`, `copepod show NB CELL`. Full REST docs at `/docs`.

## In the browser

Jupyter keys: **Shift+Enter** run and advance, **Ctrl+Enter** run, **Alt+Enter**
run and insert, **Esc / Enter** leave/enter a cell; in command mode **A / B**
insert above/below, **D D** delete, **M / Y** markdown/code, **↑ ↓** or
**K / J** move, **I I** interrupt, **0 0** restart. Edits autosave.

If the agent changes a cell while you're typing in it, you keep your text and
get a banner offering their version.

## How it works

```
browser ──websocket──┐
agent ──REST / CLI───┼─► server: notebook model ──autosave──► .ipynb
agent edits file ────┘   (watcher merges per cell)   │
                                     one ipykernel per notebook (unix sockets)
```

| File | What it does |
|---|---|
| `copepod/model.py` | Notebook model, cell ops, autosave, per-cell merge of outside edits |
| `copepod/kernels.py` | Kernel per notebook, run queue, streaming outputs, interrupt/restart |
| `copepod/server.py` | FastAPI: REST routes, websocket, file watcher |
| `copepod/cli.py` | `copepod` command |
| `copepod/static/` | Plain JS/CSS UI, no build step; libraries in `vendor/` |

## Tests

```bash
cd app
uv run playwright install chromium-headless-shell   # once, for the browser tests
uv run pytest
```

`test_model.py` covers the ops and merge rules, `test_api.py` covers REST and
real kernels, and `test_browser.py` covers a researcher and an agent in the same
notebook (Playwright). Browser tests skip themselves if no browser is installed.

## Not yet

Comments and asks, provenance stamps, jupytext pairing, long-running jobs,
auth/multi-user, MCP, non-Python kernels. See the plan.
