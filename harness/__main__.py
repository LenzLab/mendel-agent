"""Run scenarios: `uv run python -m harness run [SCENARIO ...]`. See harness/README.md."""

from __future__ import annotations

import argparse
import importlib.util
import sys
import time
import webbrowser
from datetime import datetime
from pathlib import Path

from .agent import AgentOptions
from .cleanroom import REPO, CleanRoom
from .report import render_index, render_report, runs_by_scenario, status_of
from .session import Session, SkipScenario

SCENARIOS = Path(__file__).resolve().parent / "scenarios"


def load(path: Path):
    spec = importlib.util.spec_from_file_location(f"scenario_{path.stem}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not hasattr(mod, "run"):
        sys.exit(f"harness: {path} has no run(s) function")
    return mod


OPT_IN = {"slow", "network"}  # scenarios tagged with these only run when named, or with --all / --tag


def tags_of(path: Path) -> set[str]:
    return set(getattr(load(path), "TAGS", ()))


def resolve(names: list[str], include_all: bool = False, tag: str | None = None) -> list[Path]:
    if not names:
        paths = sorted(p for p in SCENARIOS.glob("*.py") if not p.name.startswith("_"))
        if tag:
            return [p for p in paths if tag in tags_of(p)]
        return paths if include_all else [p for p in paths if not tags_of(p) & OPT_IN]
    out = []
    for n in names:
        p = Path(n)
        for cand in (p, SCENARIOS / n, SCENARIOS / f"{n}.py"):
            if cand.is_file():
                out.append(cand.resolve())
                break
        else:
            sys.exit(f"harness: no scenario {n!r} (looked in {SCENARIOS})")
    return out


STARTED = datetime.now()


def prune(runs_root: Path, scenarios: set[str], started: datetime) -> None:
    """Delete older runs of the scenarios just run; keep everything from this invocation."""
    import shutil
    cutoff = f"{started:%Y%m%d-%H%M%S}"
    for name, runs in runs_by_scenario(runs_root).items():
        if name in scenarios:
            for d, _ in runs:
                if d.name[:15] < cutoff:
                    shutil.rmtree(d, ignore_errors=True)
    render_index(runs_root)


def describe_policy(policy: dict) -> str:
    parts = []
    if policy.get("programs"):
        parts.append("commands using only " + ", ".join(policy["programs"]))
    if policy.get("tools"):
        parts.append("tools " + ", ".join(policy["tools"]))
    if policy.get("approve"):
        parts.append(f"{len(policy['approve'])} pattern(s)")
    return "; ".join(parts)


def run_one(path: Path, args, attempt: int = 1) -> str:
    mod = load(path)
    title = getattr(mod, "TITLE", None) or path.stem.replace("_", " ")
    description = (mod.__doc__ or "").strip()
    started = datetime.now()
    run_dir = Path(args.out).resolve() / (f"{started:%Y%m%d-%H%M%S}-{path.stem}"
                                          + (f"-r{attempt}" if args.repeat > 1 else ""))
    run_dir.mkdir(parents=True)
    print(f"\n▶ {title}  →  {run_dir}")

    agent_cfg = dict(getattr(mod, "AGENT", {}))
    if hasattr(mod, "RESEARCHER"):
        agent_cfg["researcher"] = dict(mod.RESEARCHER)
    for k in ("model", "permission_mode"):
        if getattr(args, k):
            agent_cfg[k] = getattr(args, k)
    if args.allow:
        agent_cfg["allowed_tools"] = list(agent_cfg.get("allowed_tools", [])) + args.allow
    opts = AgentOptions(**agent_cfg)

    room = CleanRoom.create(args.source)
    print(f"  clean room {room.base}")
    t0 = time.time()
    session = None
    pw = browser = None
    try:
        reason = mod.requires() if hasattr(mod, "requires") else None
        if reason:
            raise SkipScenario(reason)
        room.install()
        room.prepend_path(getattr(mod, "PATH", None) or [])
        room.seed(getattr(mod, "FILES", None))
        if getattr(mod, "INIT", True):
            room.init()
        room.serve()
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        browser = pw.chromium.launch(headless=not args.headed)
        w, h = getattr(mod, "VIEWPORT", (1400, 900))
        page = browser.new_context(viewport={"width": w, "height": h}).new_page()  # a context, so view_file can open tabs
        session = Session(room, run_dir, page, opts)
        js_errors: list[str] = []
        page.on("pageerror", lambda e: js_errors.append(str(e)))
        session.open()
        try:
            mod.run(session)
        except Exception as e:
            session.fail(e)
        if getattr(mod, "AUTO_CHECKS", True):
            try:
                session.final_checks()
            except Exception as e:
                session.fail(e)
        if js_errors:
            session.check(False, "no JavaScript errors in the workbench", "\n".join(js_errors[:20]))
    except Exception as e:  # setup failure: still write a report
        session = session or Session(room, run_dir, None, opts)
        session.fail(e)
    finally:
        if browser:
            browser.close()
        if pw:
            pw.stop()
        room.stop()
        room.collect(run_dir)
        if not args.keep:
            room.destroy()
    meta = {"scenario": path.stem, "title": title, "description": description,
            "started": f"{started:%Y-%m-%d %H:%M:%S}", "wall": time.time() - t0, "model": opts.model,
            "permission_mode": opts.permission_mode, "trust_workspace": opts.trust_workspace,
            "researcher": describe_policy(opts.researcher), "mendel": room.version(),
            "room": str(room.base) + ("" if args.keep else " (deleted)")}
    report = render_report(run_dir, meta, session.steps, room.log)
    render_index(run_dir.parent)
    status = status_of(session.steps)
    print(f"  {status.upper()}  report: {report}")
    if args.open:
        webbrowser.open(report.as_uri())
    return status


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m harness", description="Mendel agent test harness")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run scenarios (default: all in harness/scenarios)")
    r.add_argument("scenarios", nargs="*", help="scenario names or paths")
    r.add_argument("--model", help="Claude model for the agent (e.g. sonnet, opus)")
    r.add_argument("--permission-mode", help="override the agent's permission mode (e.g. acceptEdits)")
    r.add_argument("--allow", action="append", metavar="RULE", help="extra allowed tool rule, e.g. 'Bash(python:*)'")
    r.add_argument("--source", help=f"what to `uv tool install` (default: this checkout, {REPO})")
    r.add_argument("--out", default=str(REPO / "harness-runs"), help="where run folders go")
    r.add_argument("--keep", action="store_true", help="keep the clean room directory afterwards")
    r.add_argument("--headed", action="store_true", help="show the researcher's browser while it runs")
    r.add_argument("--open", action="store_true", help="open the report when done")
    r.add_argument("--all", action="store_true", help=f"include scenarios tagged {', '.join(sorted(OPT_IN))}")
    r.add_argument("--tag", help="run only scenarios with this tag")
    r.add_argument("--keep-old", action="store_true", help="keep earlier runs of these scenarios (default: only the latest)")
    r.add_argument("--repeat", type=int, default=1, metavar="N",
                   help="run each scenario N times (agents vary run to run; the index shows pass rates)")
    sub.add_parser("list", help="list scenarios")
    sub.add_parser("index", help="rebuild harness-runs/index.html")
    pb = sub.add_parser("publish", help="build a shareable folder with the latest run of each test")
    pb.add_argument("dir", nargs="?", default=str(REPO / "harness-site"), help="output folder (default: harness-site/)")
    a = p.parse_args(argv)

    if a.cmd == "list":
        for path in resolve([], include_all=True):
            mod = load(path)
            doc = (mod.__doc__ or "").strip().splitlines()
            tags = ",".join(sorted(getattr(mod, "TAGS", ())))
            print(f"{path.stem:24} {('[' + tags + ']') if tags else '':18} {doc[0] if doc else ''}")
        return
    if a.cmd == "index":
        print(render_index(REPO / "harness-runs"))
        return
    if a.cmd == "publish":
        from .publish import publish
        publish(REPO / "harness-runs", Path(a.dir).resolve())
        return
    results: dict[str, list[str]] = {}
    for path in resolve(a.scenarios, a.all, a.tag):
        for attempt in range(1, a.repeat + 1):
            results.setdefault(path.stem, []).append(run_one(path, a, attempt))
    if not a.keep_old:
        prune(Path(a.out).resolve(), set(results), started=STARTED)
    if len(results) > 1 or a.repeat > 1:
        print()
        for name, sts in results.items():
            passed = sts.count("pass")
            label = "SKIP" if set(sts) == {"skip"} else "PASS" if passed == len(sts) else "FAIL"
            print(f"  {label:6} {name}" + (f"  ({passed}/{len(sts)} runs passed)" if len(sts) > 1 else ""))
        print(f"  index: {Path(a.out).resolve() / 'index.html'}")
    sys.exit(0 if all(s in ("pass", "skip") for sts in results.values() for s in sts) else 1)


if __name__ == "__main__":
    main()
