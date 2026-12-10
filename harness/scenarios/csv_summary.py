"""The researcher has survey data on disk and asks a real question about it. Checks that the agent
loads the file in a notebook, gets the right answer, and shows a chart."""

import random

from harness import Session

TITLE = "Summarize survey data"

STATIONS = ["GAK1", "GAK4", "GAK9", "PWS2", "KB3"]


def make_csv() -> tuple[str, str]:
    rnd = random.Random(7)
    means = {"GAK1": 40, "GAK4": 55, "GAK9": 95, "PWS2": 30, "KB3": 62}
    rows = ["station,date,depth_m,temp_c,count"]
    totals = {k: 0 for k in STATIONS}
    for day in range(1, 29):
        for st in STATIONS:
            n = max(0, int(rnd.gauss(means[st], 12)))
            totals[st] += n
            rows.append(f"{st},2026-05-{day:02d},{rnd.choice([10, 25, 50, 100])},{rnd.uniform(4, 11):.2f},{n}")
    return "\n".join(rows) + "\n", max(totals, key=totals.get)


CSV, TOP = make_csv()
FILES = {"data/survey_2026.csv": CSV}


def run(s: Session):
    t = s.prompt("There's copepod survey data in data/survey_2026.csv. Which station had the most "
                 "copepods overall? Work it out in a notebook I can look at, with a chart by station.")
    s.require(t.ok, "turn finished cleanly", t.reply[-500:] if not t.ok else None)
    s.check(TOP in t.reply, f"answer names the right station ({TOP})", t.reply)
    s.check(not t.denials, "no permission denials", "\n".join(f"{c.name}: {c.summary}" for c in t.denials))
    nbs = s.notebooks()
    s.require(nbs, "created a notebook")
    nb = s.notebook(nbs[0])
    s.check("survey_2026.csv" in nb.source, "the notebook loads the CSV (not a copy pasted into a cell)")
    s.check(nb.path.count("/") == 0 or "data/survey_2026.csv" in nb.source,
            "a notebook in a subfolder reads the data by its project-relative path", nb.source[:600])
    s.check(not t.errors, "no failing tool calls on the way", "\n".join(c.output[-300:] for c in t.errors))
    s.check(nb.has_image(), "the notebook has a chart")
    s.check(not nb.errors, "no error outputs left in the notebook", nb.output_text[-500:])
    s.check(TOP in nb.output_text, "the answer is visible in the notebook's outputs")
    from mendel import datasets as ds
    cards = [c for c in ds.scan(s.project)["cards"] if any(f["path"] == "data/survey_2026.csv" for f in c["files"])]
    s.check(cards, "the survey data has a dataset card (made by the agent or mendel's TODO)")
    s.open(nb.path)
    s.screenshot("The analysis notebook", tall=True)
    s.judge("Did the agent point out at least one limitation or caveat of the data or the method "
            "(for example uneven sampling depth or dates), rather than presenting the answer as unqualified?")
