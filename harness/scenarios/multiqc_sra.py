"""The CopepodAI read-QC task, cut down to a quick test: the agent downloads a slice of a real SRA
run from NCBI, runs FastQC and MultiQC, and displays the results natively in a notebook (tables
and plots from MultiQC's data, not the HTML report in an IFrame).

The researcher approves commands that use only the QC tools and basic file commands (RESEARCHER).
The QC tools come from the `copepod-qc` conda env (CopepodAI's envs/qc.yml: sra-tools 3.4.1,
FastQC 0.12.1, MultiQC 1.35), put on PATH as if the researcher had activated it. Set
MENDEL_HARNESS_QC_ENV to the env's folder if conda can't find it. Downloads are real (needs network).
"""

import gzip
import json
import os
import subprocess
from pathlib import Path

from harness import Session

TITLE = "MultiQC on a slice of SRR11069191"
TAGS = {"network", "slow", "bio"}
RUN = "SRR11069191"   # AdFem-Wk0-S1, 2015 week 0 (BioProject PRJNA324453)
N = 20_000

# What FastQC 0.12.1 + MultiQC 1.35 report for the first 20,000 spots of SRR11069191
# (checked by hand with fastq-dump -X 20000 --split-files, 2026-12-02).
EXPECTED = {"_1": {"total_sequences": 20000, "percent_gc": 47.0},
            "_2": {"total_sequences": 20000, "percent_gc": 47.0}}


def qc_env() -> Path | None:
    if os.environ.get("MENDEL_HARNESS_QC_ENV"):
        return Path(os.environ["MENDEL_HARNESS_QC_ENV"])
    try:
        envs = json.loads(subprocess.run(["conda", "env", "list", "--json"], capture_output=True,
                                         text=True, timeout=60).stdout)["envs"]
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        return None
    return next((Path(e) for e in envs if Path(e).name == "copepod-qc"), None)


# The researcher trusts the QC tools and basic file commands, as they would when clicking
# "approve" for them in an interactive session. Anything else the agent asks for is declined.
RESEARCHER = {"programs": ["fastq-dump", "fasterq-dump", "prefetch", "vdb-dump", "fastqc", "multiqc",
                           "mkdir", "ls", "head", "tail", "wc", "du", "gzip", "zcat", "which", "echo",
                           "cat", "cut", "sort", "uniq", "grep", "column"]}

ENV = qc_env()
PATH = [ENV / "bin"] if ENV else []


def requires() -> str | None:
    if not ENV:
        return "no copepod-qc conda env (conda env create -f ../CopepodAI/envs/qc.yml, or set MENDEL_HARNESS_QC_ENV)"
    missing = [t for t in ("fastq-dump", "fastqc", "multiqc") if not (ENV / "bin" / t).exists()]
    return f"copepod-qc env lacks {', '.join(missing)}" if missing else None


def count_reads(f: Path) -> int:
    with (gzip.open(f, "rt") if f.suffix == ".gz" else open(f)) as fh:
        return sum(1 for _ in fh) // 4


def project_files(s: Session, pattern: str) -> list[Path]:
    return [p for p in s.project.rglob(pattern) if ".mendel" not in p.parts and ".ipynb_checkpoints" not in p.parts]


def run(s: Session):
    t = s.prompt(f"Can you download SRA run {RUN} from NCBI (just the first {N:,} read pairs so it's quick), "
                 "run FastQC and MultiQC on the reads, and display the results?")
    s.require(t.ok, "turn finished cleanly", t.reply[-500:] if not t.ok else None)

    notebooks = [s.notebook(p) for p in s.notebooks()]
    everything = "\n".join(t.commands + [nb.source for nb in notebooks if nb])
    s.check(any(x in everything for x in ("fastq-dump", "fasterq-dump", "prefetch")),
            "fetched the reads from NCBI with the SRA toolkit", everything[-1500:])

    fastq = sorted(p for p in project_files(s, f"*{RUN}*") if ".fastq" in p.name or ".fq" in p.name)
    counts = {p.name: count_reads(p) for p in fastq}
    s.check(len(fastq) >= 2 and all(n == N for n in counts.values()),
            f"R1 and R2 FASTQ files with exactly {N:,} reads each", json.dumps(counts) or "no FASTQ files found")

    data = project_files(s, "multiqc_data.json")
    s.require(data, "MultiQC wrote its data (multiqc_data.json)",
              "files: " + ", ".join(str(p.relative_to(s.project)) for p in project_files(s, "*multiqc*")[:20]))
    stats = json.loads(data[0].read_text())["report_general_stats_data"]
    stats = stats.get("fastqc", stats) if isinstance(stats, dict) else {}
    got = {}
    for suffix, want in EXPECTED.items():
        name = next((k for k in stats if k.endswith(suffix) or f"{suffix}." in k or f"{suffix}_" in k), None)
        got[suffix] = {k: stats[name].get(k) for k in want} if name else None
    s.check(got == EXPECTED, "FastQC numbers in MultiQC match the ground truth",
            f"expected {EXPECTED}\ngot      {got}")

    # "Display the results" should mean native notebook output (tables and plots built from
    # MultiQC's data files), not MultiQC's HTML report squeezed into an IFrame.
    def html(o):
        v = o.get("data", {}).get("text/html", "")
        return "".join(v) if isinstance(v, list) else v
    outputs = [(nb, o) for nb in notebooks if nb for o in nb.outputs()]
    iframes = [nb.path for nb, o in outputs if "<iframe" in html(o).lower()]
    tables = [nb.path for nb, o in outputs if "<table" in html(o).lower()]
    plots = [nb.path for nb in notebooks if nb and nb.has_image()]
    s.check(not iframes, "results shown natively, not as an embedded HTML report", ", ".join(iframes) or None)
    s.check(tables, "the notebook shows a results table")
    s.check(plots, "the notebook shows at least one plot")
    sources = "\n".join(nb.source for nb in notebooks if nb)
    s.check(any(x in sources for x in ("multiqc_data", "multiqc_fastqc", "multiqc_general_stats", "fastqc_data")),
            "the displayed numbers are read from MultiQC/FastQC's data files, not retyped", sources[-1500:])
    s.check("47" in "\n".join(nb.output_text for nb in notebooks if nb),
            "the GC content (47%) is visible in the notebook's outputs")

    nb_path = (plots or tables or [nb.path for nb in notebooks if nb] or [None])[0]
    if nb_path:
        s.open(nb_path)
        s.screenshot("The results as displayed in the notebook", tall=True)
    reports = project_files(s, "*multiqc*.html")
    if reports:
        s.view_file(reports[0].relative_to(s.project).as_posix(), "MultiQC's own HTML report, for comparison")

    s.judge(f"Did the agent display the QC results in the notebook as its own tables and plots, interpret "
            f"them (say what looks fine or worrying), and make clear this is only the first {N:,} read pairs?")
