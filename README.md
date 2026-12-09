# Mendel

Mendel is a research-buddy agent plus a workbench for doing science with it.
The workbench is a local web app where a researcher and an AI agent work in the
**same live Jupyter notebooks**. The agent adds and runs cells through a CLI/REST
API; the researcher sees them appear within a second and can edit and run cells
too, Jupyter-style. Plan and design notes: [`docs/phase1-plan.md`](docs/phase1-plan.md).

First project using it: the Lenz lab's *Neocalanus flemingeri* study
([LenzLab/CopepodAI](https://github.com/LenzLab/CopepodAI)).

## Install into your research project

Needs [uv](https://docs.astral.sh/uv/). This repo is private for now, so git
needs GitHub access (`gh auth login` then `gh auth setup-git` is easiest).

```bash
uv tool install git+https://github.com/LenzLab/mendel-agent   # puts `mendel` on your PATH
cd your-project
mendel init        # adds the .mendel/ agent files, links them from CLAUDE.md, pre-approves `mendel` for Claude Code
mendel serve .     # opens http://127.0.0.1:8765
```

Upgrade: `uv tool upgrade mendel-agent`, then **run `mendel init` again in every
project that uses mendel**, so each project's agent instructions match the new
version (it only rewrites files in `.mendel/`; your CLAUDE.md and settings are
only appended to). After an upgrade, the agent explains what's new from
[`mendel/agent/UPGRADING.md`](mendel/agent/UPGRADING.md) at the start of your
next session and offers to do any setup steps with you.

Update notices: while `mendel serve` is running it checks for new releases in
the background (about once a day). Other `mendel` commands only read that result,
so they never wait on the network, and print a one-line notice at most once a day. `mendel init` also adds a Claude Code `SessionStart` hook
(`mendel check-update --hook`), so the agent tells you at the start of a session
when there's a new release or when this project's agent files are behind the
installed mendel. Run `mendel check-update` yourself any time; set
`MENDEL_NO_UPDATE_CHECK=1` to turn checks off.

Releasing: bump `version` in `pyproject.toml` and `mendel/__init__.py`, then push
a matching tag (`git tag v0.1.0 && git push origin v0.1.0`). The update check
looks for `vX.Y.Z` tags on the repo.

Every `.ipynb` under the folder you serve appears in the sidebar (hidden
folders and `.ipynb_checkpoints` are skipped). Kernels run in Mendel's own
Python environment, which includes pandas and matplotlib. They start in the
project root, whichever folder the notebook is in, so `pd.read_csv("data/x.csv")`
works from any notebook; `$MENDEL_PROJECT_ROOT` holds the root. (Plain Jupyter
starts kernels in the notebook's folder instead.) Figures and full error
tracebacks the CLI saves for agents go to `.mendel/outputs/` (git-ignored).

## Datasets

Every dataset in a project gets a **card** in `datasets/`: a Markdown file with
YAML front matter recording where the data came from, when it was accessed, who
added it, its license, and where it's stored. Cards appear in the sidebar under
**Datasets**, with a preview of the data and warnings for anything incomplete.
The agent makes the cards (rules in [`mendel/agent/DATASETS.md`](mendel/agent/DATASETS.md));
data over 15 MB isn't stored without asking the researcher where it should go.
If a notebook reads a file with no card, mendel warns and records a TODO card.

```
mendel datasets ls | show ID | new ID ... | check [--update] | adopt [PATHS] | researcher [NAME]
```

Spec: [`docs/datasets-spec.md`](docs/datasets-spec.md).

## For agents

See [`mendel/agent/AGENTS.md`](mendel/agent/AGENTS.md) (`mendel init` copies it into your project). In short: `mendel add NB 'code' --run`,
`mendel cat NB`, `mendel show NB CELL`. Full REST docs at `/docs`.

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
| `mendel/model.py` | Notebook model, cell ops, autosave, per-cell merge of outside edits |
| `mendel/kernels.py` | Kernel per notebook, run queue, streaming outputs, interrupt/restart |
| `mendel/server.py` | FastAPI: REST routes, websocket, file watcher |
| `mendel/cli.py` | `mendel` command |
| `mendel/datasets.py` | Dataset cards: scan, validate, previews, TODOs, adopt |
| `mendel/agent/` | Files `mendel init` installs into `.mendel/`: AGENTS.md, DATASETS.md, UPGRADING.md |
| `mendel/static/` | Plain JS/CSS UI, no build step; libraries in `vendor/` |

## Tests

```bash
uv run playwright install chromium-headless-shell   # once, for the browser tests
uv run pytest
```

`test_model.py` covers the ops and merge rules, `test_api.py` covers REST and
real kernels, and `test_browser.py` covers a researcher and an agent in the same
notebook (Playwright). Browser tests skip themselves if no browser is installed.

End-to-end agent runs (a real Claude agent in a clean-room install, with asserts,
screenshots and an HTML report per run) are in [`harness/`](harness/README.md):
`uv run python -m harness run`.

## Not yet

Comments and asks, provenance stamps, jupytext pairing, long-running jobs,
auth/multi-user, MCP, non-Python kernels. See the plan.
