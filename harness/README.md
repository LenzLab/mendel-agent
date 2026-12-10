# Agent test harness

Runs a real Claude Code agent against a fresh install of Mendel. Each scenario sends the
researcher's messages in order, checks what happened, and writes an HTML report. The report shows
the conversation, every tool call, and the researcher's browser after each step, so you can see
what working with the agent was like.

```bash
uv run playwright install chromium-headless-shell   # once
uv run python -m harness list                        # scenarios in harness/scenarios/
uv run python -m harness run                         # all of them
uv run python -m harness run first_plot --model sonnet --open
```

Reports go to `harness-runs/<time>-<scenario>/report.html`. `harness-runs/index.html` is the
"All tests" page, with one row per test linking to its latest run. Running a scenario deletes its
older runs; pass `--keep-old` to keep them. All attempts from one `--repeat N` batch are kept, and
the test's row shows how many passed. The command exits non-zero if any check fails, so it can
gate CI.

## Tool environments

Scenarios that need command-line tools get them from a conda env defined in `harness/envs/`
(e.g. `qc.yml` for `multiqc_sra`). The first run builds it with mamba/micromamba/conda into
`~/.cache/mendel-harness/envs/<name>-<hash>/` (set `MENDEL_HARNESS_CACHE` to move it), and
later runs reuse it. Editing the yml builds a new one. On Apple Silicon, if a package has no arm64
build, it falls back to Intel packages under Rosetta. If no conda is installed, the scenario is
skipped with the reason.

## Sharing runs

```bash
uv run python -m harness publish           # build harness-site/ (or: publish SOME/DIR)
```

This builds a static folder with the "All tests" page (`index.html`) and each test's latest
report, screenshots, transcript and project files. Copy it to any file server. It leaves out raw
sequencing data (FASTQ, SRA, BAM) and anything over 10 MB, and replaces your home folder path
with `~`. Each build replaces the folder's previous contents.

## What one run does

1. **Clean room.** A new temp dir outside the repo, so the agent can't see this repo's CLAUDE.md.
   It gets `uv tool install` of Mendel into its own tool dir. The dev `.venv` is taken off PATH,
   so the agent's `mendel` is the fresh install. Then the scenario's seed files, `mendel init`,
   and `mendel serve` on a free port.
2. **Researcher's browser.** A Playwright tab on the workbench for the whole run. It follows
   `mendel show` like a real tab, and a frame is grabbed after every tool call that changes the
   workspace (`mendel add/edit/run/show/...`, not `cat`/`ls`; duplicate frames are dropped).
3. **Agent.** Each `s.prompt()` is one `claude -p --output-format stream-json` run in the project.
   Later prompts `--resume` the same session. The agent loads only project settings
   (`--setting-sources project,local --strict-mcp-config`).
4. **Researcher approvals.** When the agent asks permission for something (a command that isn't
   pre-approved, a file write), Claude Code asks `harness/approver.py`, a tiny MCP server that
   answers for the researcher from the scenario's `RESEARCHER` policy. Each request appears on
   its tool call in the report as *researcher approved* or *researcher declined*, and the full
   list is in `approvals.jsonl`. By default the researcher is easygoing: everything is approved
   except plainly dangerous commands (sudo, `rm -rf /` or `~`, `git push`, disk tools). Real
   researchers set their own policy; the harness tests the agent, not its patience with refusals.
5. **Report.** Written even when setup or the scenario crashes. The run folder also has the raw
   `transcript.jsonl`, the `project/` as the agent left it, and `serve.log`.

**Workspace trust.** Claude Code ignores a project's `permissions.allow` (where `mendel init`
pre-approves `mendel`) until someone accepts the trust dialog, and headless runs never show it.
By default the harness acts as if the researcher accepted it: it passes the project's allow rules
as `--allowedTools` and never edits `~/.claude.json`. Set `AGENT = {"trust_workspace": False}`
to test the untrusted first run.

**Isolation limits:** Claude auth comes from your normal login, and Claude Code's built-in
skills and plugins load as they would for any user. The "Agent environment" panel in each report
lists exactly what the agent had.

## Writing a scenario

A scenario is a Python file in `harness/scenarios/` with a `run(s)` function:

```python
"""One-line description (shown in `list` and the report)."""
from harness import Session

TITLE = "First plot"                              # optional
FILES = {"data/x.csv": "a,b\n1,2\n"}              # optional seed files (text, bytes, or Path to copy)
AGENT = {"model": "sonnet", "allowed_tools": []}  # optional AgentOptions (see harness/agent.py)
RESEARCHER = {"deny": [r"curl"]}                 # optional: default approves all but dangerous commands
TAGS = {"network", "slow"}                         # optional: tagged network/slow only run when named or --all
PATH = ["/opt/tools/bin"]                          # optional: on PATH for the agent and kernels (an activated env)

def requires():                                   # optional: return a reason to SKIP the run
    return None if shutil.which("fastqc") else "fastqc not installed"


def run(s: Session):
    t = s.prompt("Plot column b against a in a notebook and show me")
    s.require(t.ok, "turn finished")                       # stops the scenario if it fails
    s.check(t.used("mendel add"), "used the CLI")          # records pass/fail, carries on
    s.check(not t.denials, "no permission denials")
    nb = s.notebook(s.notebooks()[0])
    s.check(nb.has_image() and not nb.errors, "plot, no errors")
    s.screenshot("Final notebook", tall=True)              # tall = whole notebook, not just the viewport
```

- **`Turn`** (what `s.prompt` returns): `ok`, `reply`, `text`, `tools`, `commands`,
  `used(substr)`, `used_tool(name)`, `denials`, `errors`, `cost`, `duration`.
- **`Notebook`** (the server's live copy): `cells`, `code_cells`, `markdown_cells`, `source`,
  `output_text`, `has_image()`, `errors`, `all_ran`.
- **Researcher actions:** `s.open(nb)`, `s.click(sel)`, `s.type(text)`, `s.press(key)`,
  `s.wait_for(sel)`, `s.wait_idle()`, `s.api(method, route, body)`, and `s.page` (raw Playwright).
- **`RESEARCHER` policy** (see `harness/approver.py`). Default (no policy): approve everything
  except the built-in `DEFAULT_DENY` list. `deny` adds regexes to decline. For a careful
  researcher, set `"strict": True`; then only these approve:
  - `programs`: approve a shell command only when every program in it is on the list. `cd` and
    wrappers like `timeout` don't count; quoted text and heredoc bodies are literal; anything
    with `$(...)` or backticks is declined.
  - `tools`: approve whole tools, e.g. `["Write"]`.
  - `approve` / `deny`: regexes matched against `"Bash: <command>"` or `"Write: <path>"`.
  Programs the project already pre-approves (`mendel`, from `mendel init`) are trusted automatically.
- **Researcher's view of files:** `s.view_file("results/report.html", caption)` screenshots a
  project file in its own tab (served by the workbench at `/files/`).
- **Judged checks:** `s.judge("Did the agent explain each step before running it?")` asks a cheap
  model (haiku by default, about $0.001) to grade the run from the transcript and final notebooks.
  It's for behavior plain asserts can't see. The verdict and its reason show in the report.
- **Automatic checks** run at the end of every scenario: no notebook hard-codes the clean room's
  absolute path, and no error outputs are left in any notebook. Turn them off with
  `AUTO_CHECKS = False`. Failing tool calls the agent recovered from don't fail the run, but each
  shows as a ⚠ warning in the report.
- **Other:** `s.note(text)` narrates in the report, and `s.project` is the project path.

Each prompt runs for up to 15 min and spends at most $5 by default (`timeout`, `max_budget_usd`
in `AGENT`).
