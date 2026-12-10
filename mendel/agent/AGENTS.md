# Mendel: using the workbench (for agents)

The researcher has the workbench open in a browser. Everything you do to a
notebook through the `mendel` CLI shows up on their screen live, and they can
edit and run the same cells. **Work in notebooks they can see, not in a
private REPL.**

Start it (once, from the project root) if it isn't running:
`mendel serve .` (UI at http://127.0.0.1:8765). The CLI finds the running
server automatically from `.mendel/server.json`.

## Commands

```
mendel status                          # is the workbench running? project root, outputs folder
mendel ls                              # list notebooks
mendel cat NB                          # cells with ids, sources and outputs (read this first)
mendel new NB --show                   # create a notebook and open it on the researcher's screen
mendel add NB 'SOURCE' --run           # append a code cell and run it; prints the outputs
mendel add NB - --run <<'EOF'          # multi-line source from stdin
...
EOF
mendel add NB --file cell.py --run     # source from a file (best for code with {}, quotes, f-strings)
mendel add NB '## Heading' --md        # markdown cell (narrative, findings, decisions)
mendel add NB 'x' --after CELL_ID      # position: --after / --before CELL_ID / --index N
mendel edit NB CELL_ID 'SOURCE' --run  # replace a cell's source (and re-run it; --file works too)
mendel run NB [CELL_ID ...]            # run cells (default: all, top to bottom)
mendel rm NB CELL_ID / mv NB CELL_ID N # delete / move a cell
mendel show NB [CELL_ID]               # scroll the researcher's view to a cell ("look here")
mendel interrupt NB / restart NB       # stop a running cell / fresh kernel
```

`NB` is a path like `analysis/qc.ipynb` (relative to the project or your cwd).

## How it behaves

- **One shared kernel per notebook.** Variables you define are visible to the
  researcher's cells and vice versa. `restart` wipes them, so ask first.
- **Kernels start in the project root**, whichever folder the notebook is in.
  Write paths in cells relative to the project root (`pd.read_csv("data/x.csv")`
  works from `analysis/qc.ipynb`), and never paste in absolute paths: the
  notebook has to work on the researcher's machine too. `$MENDEL_PROJECT_ROOT`
  holds the root if you need it.
- **`--run` waits** and prints text outputs. Images are saved to
  `.mendel/outputs/` and their paths printed. Open them and check your figures
  before you describe them.
- **Show results natively in the notebook.** When a tool writes an HTML report
  (MultiQC, FastQC, ...), read its data files (e.g. MultiQC's
  `multiqc_data/*.txt` or `multiqc_data.json`) with pandas and show the numbers
  that matter as tables and matplotlib plots, with a markdown cell saying what
  they mean. Don't embed the HTML report. If the researcher wants the full
  report, give its path; the workbench serves project files at
  `/files/<path from project root>`, so they can open it in a new tab.
- **Errors come back as one line**, e.g.
  `FileNotFoundError: ... (cell line 2)`, plus the path of the full traceback in
  `.mendel/outputs/`. Read or grep that file when the one line isn't enough.
- **Errors stop the run** (like Jupyter): cells queued after a failing cell
  are reported as `aborted`.
- **The researcher's typing wins.** If you edit a cell they're typing in, you
  get `409` and your version is shown to them as a suggestion. Add a new
  cell instead, or wait.
- **Editing the `.ipynb` file directly also works** (it's merged per cell
  within about a second), but the CLI is safer and gives you outputs.
- API docs for anything the CLI doesn't cover: `/docs` on the server.

## Good habits

- Put a short markdown cell before each step saying what you're doing and why.
- Keep cells small; one idea per cell, so the researcher can re-run pieces.
- Use `show` when you want them to look at something, and say why in a
  markdown cell next to it.

## Data: every dataset gets a card

**Whenever the researcher gives you data, points you at data, or asks you to get
data, register it as a dataset before (or while) you use it.** Read
`.mendel/DATASETS.md` first: it has the rules (what to record, and when to ask
the researcher where large data should be stored). **The card never blocks the
task:** fill it from what you already know, don't run extra lookups for it, and
list anything missing in your reply. In short:

```
mendel datasets ls                      # what's registered (and what has problems)
mendel datasets new ID --kind external --source-url URL   # card for a request, before fetching
mendel datasets set ID status=available accessed_at=now --log 'downloaded'  # update a card (don't hand-edit)
mendel datasets check [--update]        # validate; --update records sizes and checksums
mendel show --dataset ID                # open a card on the researcher's screen
```

If `mendel add`/`edit` warns that a cell reads data with no card, it has
recorded a TODO card: tell the researcher, and fill it in with them.

## Updates

At session start a hook runs `mendel check-update --hook`; if it reports a
newer mendel or out-of-date agent files, tell the researcher and offer to
upgrade. An upgrade is two steps, and the second is easy to forget:

1. `uv tool upgrade mendel-agent`
2. `mendel init` in **this project and every other project that uses mendel**,
   so each one's `.mendel/AGENTS.md` (these instructions) matches the new
   version. Recommend this every time mendel is upgraded.

After an upgrade the hook tells you which sections of `.mendel/UPGRADING.md`
are new. Explain them to the researcher briefly, offer the setup steps, then run
`mendel check-update --ack`.
