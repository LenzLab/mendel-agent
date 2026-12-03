"""Build a shareable copy of the latest run of each test: a static folder to put on any file server."""

from __future__ import annotations

import shutil
from html import escape
from pathlib import Path

from .report import CSS, render_index, runs_by_scenario

# Raw sequencing data is big and is re-downloadable; reports, notebooks, figures and logs are what matter.
DROP_SUFFIXES = (".fastq", ".fq", ".fastq.gz", ".fq.gz", ".sra", ".bam", ".sam", ".cram")
MAX_BYTES = 10 * 1024 * 1024
TEXT_SUFFIXES = {".html", ".json", ".jsonl", ".md", ".txt", ".log", ".ipynb", ".csv", ".tsv", ".py", ".yml"}


def keep(path: Path) -> bool:
    name = path.name.lower()
    return not name.endswith(DROP_SUFFIXES) and path.stat().st_size <= MAX_BYTES


def scrub(path: Path, home: str) -> None:
    """Don't publish the local home folder path (it names the machine's user)."""
    if path.suffix.lower() in TEXT_SUFFIXES:
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return
        if home in text:
            path.write_text(text.replace(home, "~"), encoding="utf-8")


def listing(folder: Path, dropped: list[str]) -> None:
    """index.html for a run's project/ folder: Pages has no directory listings."""
    files = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file() and p.name != "index.html")
    items = "".join(f'<li><a href="{escape(f)}">{escape(f)}</a></li>' for f in files)
    note = (f"<p class='tmeta'>Not published (raw data or over 10 MB): {escape(', '.join(dropped))}</p>"
            if dropped else "")
    (folder / "index.html").write_text(
        f"<!doctype html><meta charset='utf-8'><title>Files the run left</title><style>{CSS}</style>"
        f"<div class='wrap'><p><a href='../report.html'>← report</a></p><h1 style='font-size:18px'>Files the agent's "
        f"project held at the end of the run</h1>{note}<ul>{items}</ul></div>", encoding="utf-8")


def build_site(runs_root: Path, site: Path) -> list[str]:
    """Copy the latest run of each test into site/ and write its index. Returns the runs published."""
    site.mkdir(parents=True, exist_ok=True)
    home = str(Path.home())
    published = []
    for name, runs in sorted(runs_by_scenario(runs_root).items()):
        src, _ = runs[0]
        dest = site / src.name
        dropped = []
        for f in src.rglob("*"):
            if f.is_dir():
                continue
            rel = f.relative_to(src)
            if not keep(f):
                dropped.append(rel.as_posix())
                continue
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, out)
            scrub(out, home)
        if (dest / "project").is_dir():
            listing(dest / "project", [d.removeprefix("project/") for d in dropped if d.startswith("project/")])
        published.append(src.name)
    render_index(site)
    scrub(site / "index.html", home)
    return published


def publish(runs_root: Path, out_dir: Path) -> None:
    """Build the site into out_dir, replacing whatever was there."""
    if not runs_by_scenario(runs_root):
        raise SystemExit("harness: no runs to publish; run some scenarios first")
    if out_dir.exists():
        shutil.rmtree(out_dir)
    names = build_site(runs_root, out_dir)
    print(f"built {out_dir} with the latest run of {len(names)} tests: {', '.join(names)}")
    print(f"  copy the folder to your file server; the entry page is index.html")
