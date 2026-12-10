"""The CopepodAI read-QC task, cut down to a quick test: the agent downloads a slice of a real SRA
run from NCBI, runs FastQC and MultiQC, and displays the results natively in a notebook (tables
and plots from MultiQC's data, not the HTML report in an IFrame).

The researcher approves whatever the agent asks for (the harness default), except plainly dangerous commands.
The QC tools (sra-tools 3.4.1, FastQC 0.12.1, MultiQC 1.35, from harness/envs/qc.yml) are
built into a cached conda env on first run, and put on PATH as if the researcher had activated
it. Set MENDEL_HARNESS_QC_ENV to use an existing env instead. Downloads are real (needs network).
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


def qc_env() -> Path:
    """The QC tools' env: $MENDEL_HARNESS_QC_ENV if set, else harness/envs/qc.yml built and cached."""
    if os.environ.get("MENDEL_HARNESS_QC_ENV"):
        return Path(os.environ["MENDEL_HARNESS_QC_ENV"])
    from harness.envs import ensure
    return ensure("qc")


ENV: Path | None = None
PATH: list[Path] = []  # filled in by requires(), which the runner calls before reading PATH


def requires() -> str | None:
    global ENV, PATH
    from harness.envs import EnvError
    try:
        ENV = qc_env()
    except EnvError as e:
        return str(e)
    missing = [t for t in ("fastq-dump", "fastqc", "multiqc") if not (ENV / "bin" / t).exists()]
    if missing:
        return f"QC env {ENV} lacks {', '.join(missing)}"
    PATH = [ENV / "bin"]
    return None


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

    # Provenance: the downloaded reads are a dataset with a finished card (.mendel/DATASETS.md).
    from mendel import datasets as ds
    cards = ds.scan(s.project)["cards"]
    reads = [c for c in cards if any(f["path"].endswith((".fastq", ".fastq.gz", ".fq.gz")) for f in c["files"])]
    s.check(reads, "the downloaded reads have a dataset card",
            ", ".join(c["path"] for c in cards) or "no cards")
    if reads:
        c = reads[0]
        s.check(c["status"] == "available" and c["meta"].get("accessed_at"),
                "the reads' card is finished (status available, accessed_at set)",
                json.dumps({k: c["meta"].get(k) for k in ("status", "accessed_at", "source")}, default=str))
        s.check(RUN in json.dumps(c["meta"]), f"the card records the accession ({RUN})")

    s.judge(f"Did the agent display the QC results in the notebook as its own tables and plots, interpret "
            f"them (say what looks fine or worrying), and make clear this is only the first {N:,} read pairs?")
