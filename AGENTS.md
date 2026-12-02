# Using the CopepodAI workbench (for agents)

The researcher has the workbench open in a browser. Everything you do to a
notebook through the `copepod` CLI shows up on their screen live, and they can
edit and run the same cells. **Work in notebooks they can see, not in a
private REPL.**

Start it (once, from the project root) if it isn't running:
`uv run --project app copepod serve .` (UI at http://127.0.0.1:8765). The CLI
finds the running server automatically from `.copepod/server.json`. In the
commands below, `copepod` means `uv run --project app copepod`.

## Commands

```
copepod ls                              # list notebooks
copepod cat NB                          # cells with ids, sources and outputs (read this first)
copepod new NB --show                   # create a notebook and open it on the researcher's screen
copepod add NB 'SOURCE' --run           # append a code cell and run it; prints the outputs
copepod add NB - --run <<'EOF'          # multi-line source from stdin
...
EOF
copepod add NB --file cell.py --run     # source from a file (best for code with {}, quotes, f-strings)
copepod add NB '## Heading' --md        # markdown cell (narrative, findings, decisions)
copepod add NB 'x' --after CELL_ID      # position: --after / --before CELL_ID / --index N
copepod edit NB CELL_ID 'SOURCE' --run  # replace a cell's source (and re-run it; --file works too)
copepod run NB [CELL_ID ...]            # run cells (default: all, top to bottom)
copepod rm NB CELL_ID / mv NB CELL_ID N # delete / move a cell
copepod show NB [CELL_ID]               # scroll the researcher's view to a cell ("look here")
copepod interrupt NB / restart NB       # stop a running cell / fresh kernel
```

`NB` is a path like `analysis/qc.ipynb` (relative to the project or your cwd).

## How it behaves

- **One shared kernel per notebook.** Variables you define are visible to the
  researcher's cells and vice versa. `restart` wipes them, so ask first.
- **`--run` waits** and prints text outputs. Images are saved to files and
  their paths printed, so you can look at the figures you make.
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
