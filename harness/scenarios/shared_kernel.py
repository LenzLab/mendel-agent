"""The researcher types and runs a cell in the browser, then asks the agent about the variable it
made. The agent should use the shared kernel (not redefine the data) and add to the same notebook."""

from harness import Session, cell_source

TITLE = "Researcher and agent share a kernel"
NB = "scratch.ipynb"


def run(s: Session):
    s.api("POST", "/api/notebooks", {"path": NB})
    s.open(NB)
    s.click(".cell .CodeMirror")
    s.type("samples = [3.1, 2.7, 4.4, 3.9]")
    s.press("Shift+Enter")
    s.wait_idle()
    s.screenshot("Researcher ran a cell by hand")

    t = s.prompt(f"In {NB} I just put some measurements in a variable called `samples`. "
                 "What are their mean and standard deviation? Put the calculation in the notebook.")
    s.require(t.ok, "turn finished cleanly", t.reply[-500:] if not t.ok else None)
    nb = s.notebook(NB)
    agent_cells = [c for c in nb.code_cells[1:] if cell_source(c).strip()]
    s.check(agent_cells, "agent added code to the same notebook")
    s.check(not any("samples =" in cell_source(c) or "samples=" in cell_source(c) for c in agent_cells),
            "did not redefine `samples` (used the shared kernel)", "\n---\n".join(cell_source(c) for c in agent_cells))
    s.check("3.525" in nb.output_text or "3.52" in nb.output_text, "mean (3.525) shows in the outputs", nb.output_text)
    s.check("3.52" in t.reply, "reply states the mean", t.reply)
    srcs = [cell_source(c) for c in nb.cells]
    s.check(srcs[-1] == "" and "" not in srcs[:-1], "the researcher's empty cell stays at the bottom",
            "\n".join(f"{i}: {x[:40]!r}" for i, x in enumerate(srcs)))
    s.screenshot("After the agent answered", tall=True)

