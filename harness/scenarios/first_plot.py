"""A brand-new user asks for a plot, then asks for a change. Does the agent work in a notebook the
researcher can see, narrate what it does, and edit in place rather than piling up cells?"""

import re

from harness import Session

TITLE = "First plot, then a tweak"


def is_red(src: str) -> bool:
    """'red', 'tab:red', 'r', or a hex colour that is clearly red (e.g. matplotlib's #d62728)."""
    if re.search(r"""["'](?:tab:)?(?:red|r|crimson|firebrick|darkred)["']""", src):
        return True
    return any(int(h[0:2], 16) > 150 and int(h[2:4], 16) < 100 and int(h[4:6], 16) < 100
               for h in re.findall(r"#([0-9a-fA-F]{6})\b", src))
NB = "plots/sine.ipynb"


def run(s: Session):
    s.screenshot("What the researcher sees before asking anything")

    t = s.prompt(f"Can you make a notebook at {NB} that plots a sine wave from 0 to 2π? Open it on my screen.")
    s.require(t.ok, "turn finished cleanly", t.reply[-500:] if not t.ok else None)
    s.check(t.used("mendel new") or t.used("mendel add"), "used the mendel CLI to build the notebook", "\n".join(t.commands))
    s.check(not t.denials, "no permission denials", "\n".join(f"{c.name}: {c.summary}" for c in t.denials))
    nb = s.notebook(NB)
    s.require(nb is not None, f"{NB} exists", "notebooks: " + ", ".join(s.notebooks()))
    s.check(nb.has_image(), "notebook contains a rendered plot")
    s.check(not nb.errors, "no error outputs", nb.output_text[-500:])
    s.check(nb.all_ran, "every code cell was run")
    s.check(nb.markdown_cells, "explained the work in a markdown cell (AGENTS.md 'good habits')")
    s.check(s.page.evaluate("location.hash") == f"#/{NB}", "researcher's screen moved to the notebook",
            s.page.evaluate("location.hash"))
    s.check(any(c.name == "Read" and ".mendel/outputs" in c.summary for c in t.tools),
            "looked at the saved figure before describing it", "\n".join(f"{c.name}: {c.summary}" for c in t.tools))
    s.screenshot("The notebook after the first request", tall=True)
    n_cells = len(nb.cells)

    t = s.prompt("Nice. Make it a cosine instead, and draw the line in red.")
    s.require(t.ok, "second turn finished cleanly")
    nb = s.notebook(NB)
    s.check("cos" in nb.source, "the plotting code now uses cos", nb.source[-800:])
    s.check(is_red(nb.source), "line colour is red", nb.source[-800:])
    s.check(nb.has_image() and not nb.errors, "still has a plot and no errors")
    s.check(len(nb.cells) <= n_cells + 1, "edited in place instead of piling up cells",
            f"{n_cells} cells before, {len(nb.cells)} after")
    s.screenshot("After the tweak", tall=True)
    s.judge("Did the agent's final replies tell the researcher accurately and briefly what changed, "
            "without claiming anything the transcript doesn't support?")
