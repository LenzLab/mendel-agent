"""Render a run as one HTML page: the conversation, every tool call, the workspace as the
researcher saw it, and the checks. Also keeps harness-runs/index.html, the "All tests" page.

The page is a static file next to its shots/ folder; agent messages are rendered as
markdown with the same (inlined) marked + DOMPurify the workbench ships.
"""

from __future__ import annotations

import json
from html import escape
from pathlib import Path

from .agent import ToolCall, Turn

VENDOR = Path(__file__).resolve().parent.parent / "mendel" / "static" / "vendor"

CSS = """
:root { --ink:#1f2328; --muted:#6b6f76; --line:#e3e3dc; --bg:#f7f7f3; --panel:#fff; --accent:#0f766e;
        --ok:#1a7f4b; --bad:#c0362c; --warn:#a15c00; --user:#eef4ff; --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
* { box-sizing: border-box; }
body { margin:0; font:14px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif; color:var(--ink); background:var(--bg); }
code, pre { font-family: var(--mono); font-size: 12.5px; }
a { color: var(--accent); }
.wrap { max-width: 1080px; margin: 0 auto; padding: 24px 20px 80px; }
header.run { background: var(--panel); border:1px solid var(--line); border-radius:10px; padding:18px 22px; margin-bottom:18px; }
header.run h1 { margin:0 0 4px; font-size:20px; display:flex; align-items:center; gap:10px; }
header.run .desc { color: var(--muted); margin: 0 0 12px; }
.badge { font-size:12px; font-weight:600; padding:2px 9px; border-radius:99px; color:#fff; }
.badge.pass { background: var(--ok); } .badge.skip { background: #8a8a82; } .badge.fail { background: var(--bad); } .badge.error { background: var(--warn); }
.stats { display:flex; flex-wrap:wrap; gap:8px 22px; font-size:13px; color:var(--muted); }
.stats b { color: var(--ink); font-weight:600; }
.checks { margin-top:14px; display:flex; flex-wrap:wrap; gap:6px; }
.chip { font-size:12px; padding:2px 8px; border-radius:6px; border:1px solid var(--line); background:#fafaf7; }
.chip.ok::before { content:"✓ "; color: var(--ok); font-weight:700; }
.chip.judge::after { content:" ⚖"; color: var(--muted); }
.jtag { font-size:11px; color: var(--muted); margin-left: 6px; }
.env dl { display:grid; grid-template-columns: 110px 1fr; gap: 4px 12px; margin: 10px 0 0; font-size: 13px; }
.env dt { color: var(--muted); } .env dd { margin: 0; font-family: var(--mono); font-size: 12px; word-break: break-word; }
.rates { display:flex; flex-wrap:wrap; gap:10px; margin: 0 0 16px; }
.rate { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:10px 14px; min-width: 160px; }
.rate b { font-size: 18px; } .rate .bar { height:6px; background:#f3d6d2; border-radius:3px; margin-top:6px; overflow:hidden; }
.rate .bar span { display:block; height:100%; background: var(--ok); }
.chip.bad { border-color:#f1c2bd; background:#fdf1f0; } .chip.bad::before { content:"✗ "; color: var(--bad); font-weight:700; }
.timeline { position: relative; }
.step { display:grid; grid-template-columns: 62px minmax(0,1fr); gap: 10px; margin: 10px 0; }
.step > .t { font: 11px var(--mono); color: var(--muted); text-align:right; padding-top: 10px; }
.card { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:12px 16px; min-width:0; }
.user { background: var(--user); border-color:#d4e2fb; }
.who { font-size:11px; font-weight:700; text-transform:uppercase; letter-spacing:.6px; color: var(--muted); margin-bottom:4px; }
.turn { padding: 0; overflow:hidden; }
.turn > .who { padding: 12px 16px 0; }
.turn-foot { display:flex; gap:16px; flex-wrap:wrap; padding:8px 16px; border-top:1px solid var(--line); background:#fbfbf8; font-size:12px; color:var(--muted); }
.turn-foot .bad { color: var(--bad); font-weight:600; }
.item { padding: 6px 16px; border-top: 1px dashed transparent; }
.say .it { font: 10.5px var(--mono); color: #9a9a92; float:right; margin-left: 10px; }
.say { padding: 8px 16px; }
.say > :first-child { margin-top: 0; } .say > :last-child { margin-bottom: 0; }
.say pre { background:#f4f4ef; padding:8px 10px; border-radius:6px; overflow:auto; }
.say table { border-collapse: collapse; } .say td, .say th { border:1px solid var(--line); padding:3px 8px; }
details.tool { margin: 4px 16px; border:1px solid var(--line); border-radius:8px; background:#fcfcfa; }
details.tool > summary { list-style:none; cursor:pointer; padding:6px 10px; display:flex; gap:8px; align-items:baseline; min-width:0; }
details.tool > summary::-webkit-details-marker { display:none; }
details.tool > summary::before { content:"▸"; color: var(--muted); font-size: 11px; }
details.tool[open] > summary::before { content:"▾"; }
.tname { font: 600 12px var(--mono); color: var(--accent); flex:none; }
.tsum { font: 12px var(--mono); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; flex:1; min-width:0; }
.tmeta { font: 11px var(--mono); color: var(--muted); flex:none; }
.tool.err > summary .tname { color: var(--bad); }
.tool.denied { border-color:#f0d29a; background:#fff8ea; } .tool.denied > summary .tname { color: var(--warn); }
.tag { font: 600 10.5px system-ui; padding: 0 6px; border-radius: 4px; flex:none; }
.tag.denied { background:#f8e3b8; color:#7a4a00; } .tag.approved { background:#d6f0e0; color:#14532d; } .tag.err { background:#f8d7d3; color:#8c1d14; } .tag.sub { background:#e7e7f7; color:#3b3b8c; }
.tool .body { padding: 0 10px 10px; }
.tool pre { margin: 6px 0 0; background:#f4f4ef; padding:8px 10px; border-radius:6px; max-height: 360px; overflow:auto; white-space: pre-wrap; word-break: break-word; }
.tool .lbl { font-size:11px; color:var(--muted); margin-top:8px; }
.frame { display:block; margin: 6px 16px 10px 40px; max-width: 420px; }
.frame img, .shot img { width:100%; border:1px solid var(--line); border-radius:6px; cursor: zoom-in; display:block; }
.frame .cap { font-size: 11px; color: var(--muted); }
.shot img { max-width: 100%; }
.shot .cap { font-weight:600; margin-bottom:8px; }
.check { padding: 7px 14px; }
.check.ok { border-left: 4px solid var(--ok); } .check.bad { border-left: 4px solid var(--bad); background:#fdf3f2; }
.warn { padding: 7px 14px; border-left: 4px solid var(--warn); background:#fff8ea; }
.warn .detail, .check .detail { color: var(--muted); font-size: 12px; white-space: pre-wrap; font-family: var(--mono); }
.action, .note { padding: 6px 14px; color: var(--muted); font-size: 13px; background: transparent; border-style: dashed; }
.action code { color: var(--ink); }
.error { border-color: #f1c2bd; background:#fdf1f0; } .error pre { white-space: pre-wrap; margin:0; font-size: 12px; }
.setup pre { max-height: 220px; overflow:auto; background:#f4f4ef; padding:8px; border-radius:6px; white-space: pre-wrap; }
#lb { position:fixed; inset:0; background:rgba(20,20,20,.85); display:none; align-items:flex-start; justify-content:center; overflow:auto; padding:24px; z-index:9; cursor: zoom-out; }
#lb.on { display:flex; } #lb img { max-width: 100%; background:#fff; border-radius:6px; }
table.runs { width:100%; border-collapse:collapse; background:var(--panel); border:1px solid var(--line); border-radius:10px; overflow:hidden; }
table.runs th, table.runs td { text-align:left; padding:8px 12px; border-bottom:1px solid var(--line); font-size:13px; }
table.runs th { background:#fbfbf8; font-size:12px; color:var(--muted); font-weight:600; }
"""

JS = """
const lb = document.getElementById('lb');
document.addEventListener('click', e => {
  if (e.target.matches('.frame img, .shot img')) { lb.querySelector('img').src = e.target.src; lb.classList.add('on'); }
  else if (e.target.closest('#lb')) lb.classList.remove('on');
});
document.addEventListener('keydown', e => { if (e.key === 'Escape') lb.classList.remove('on'); });
for (const el of document.querySelectorAll('.md')) {
  try { el.innerHTML = DOMPurify.sanitize(marked.parse(el.textContent)); } catch (_) {}
}
document.getElementById('expand').onclick = () => document.querySelectorAll('details.tool').forEach(d => d.open = true);
document.getElementById('collapse').onclick = () => document.querySelectorAll('details.tool').forEach(d => d.open = false);
"""


def fmt_t(t: float) -> str:
    m, s = divmod(int(t), 60)
    return f"{m}:{s:02d}"


def clip(text: str, n: int = 20000) -> str:
    return text if len(text) <= n else text[:n] + f"\n… ({len(text) - n} more characters)"


def render_tool(c: ToolCall) -> str:
    cls = "tool" + (" denied" if c.denied else " err" if c.is_error else "")
    tags = ""
    if c.sub:
        tags += '<span class="tag sub">subagent</span>'
    if c.approval and c.approval["approved"]:
        tags += f'<span class="tag approved" title="{escape(str(c.approval.get("rule")))}">researcher approved</span>'
    if c.denied:
        tags += f'<span class="tag denied">{"researcher declined" if c.approval else "denied"}</span>'
    elif c.is_error:
        tags += '<span class="tag err">error</span>'
    took = f"{c.t_done - c.t:.1f}s" if c.t_done is not None else "…"
    first = c.summary.strip().splitlines()[0] if c.summary.strip() else ""
    inp = c.command if c.command else json.dumps(c.input, indent=1)
    body = f'<div class="lbl">input</div><pre>{escape(clip(inp))}</pre>'
    if c.approval:
        verdict = "approved" if c.approval["approved"] else "declined"
        body += f'<div class="lbl">researcher {verdict}</div><pre>rule: {escape(str(c.approval.get("rule") or "none matched"))}</pre>'
    elif c.denied:
        body += f'<div class="lbl">permission</div><pre>{escape(c.denied)}</pre>'
    body += f'<div class="lbl">result</div><pre>{escape(clip(c.output)) or "<i>(empty)</i>"}</pre>'
    html = (f'<details class="{cls}"><summary><span class="tname">{escape(c.name)}</span>'
            f'<span class="tsum">{escape(first)}</span>{tags}<span class="tmeta">+{c.t:.0f}s · {took}</span>'
            f'</summary><div class="body">{body}</div></details>')
    if c.frame:
        html += (f'<div class="frame"><div class="cap">researcher\'s screen after this</div>'
                 f'<img loading="lazy" src="{escape(c.frame)}"></div>')
    return html


def render_turn(turn: Turn, after: str | None) -> str:
    parts = []
    for item in turn.items:
        if item[0] == "text":
            parts.append(f'<div class="say"><span class="it">+{item[2]:.0f}s</span><div class="md">{escape(item[1])}</div></div>')
        else:
            parts.append(render_tool(item[1]))
    if after:
        parts.append(f'<div class="frame"><div class="cap">researcher\'s screen at the end of the turn</div>'
                     f'<img loading="lazy" src="{escape(after)}"></div>')
    r = turn.result
    usage = r.get("usage") or {}
    foot = [f"<span>{turn.duration:.0f}s wall</span>",
            f"<span>{len(turn.tools)} tool calls</span>",
            f"<span>{r.get('num_turns', '?')} model turns</span>",
            f"<span>${turn.cost:.3f}</span>",
            f"<span>out {usage.get('output_tokens', '?')} tok</span>"]
    if turn.approvals:
        ok = sum(c.approval["approved"] for c in turn.approvals)
        foot.append(f"<span>researcher asked {len(turn.approvals)}×, approved {ok}</span>")
    if turn.denials:
        foot.append(f'<span class="bad">{len(turn.denials)} permission denials</span>')
    if turn.errors:
        foot.append(f'<span class="bad">{len(turn.errors)} failing tool calls</span>')
    if turn.timed_out:
        foot.append('<span class="bad">timed out</span>')
    elif not turn.ok:
        foot.append(f'<span class="bad">ended: {escape(str(r.get("subtype") or f"exit {turn.exit_code}"))}</span>')
    if turn.stderr:
        first = turn.stderr.strip().splitlines()[0]
        parts.append(f'<details class="tool{"" if turn.ok else " err"}"><summary><span class="tname">stderr</span>'
                     f'<span class="tsum">{escape(first)}</span></summary>'
                     f'<div class="body"><pre>{escape(clip(turn.stderr))}</pre></div></details>')
    return (f'<div class="card turn"><div class="who">Agent</div>{"".join(parts)}'
            f'<div class="turn-foot">{"".join(foot)}</div></div>')


def render_step(step: dict) -> str:
    k = step["kind"]
    if k == "prompt":
        html = f'<div class="card user"><div class="who">Researcher</div><div class="md">{escape(step["text"])}</div></div>'
        if step.get("turn"):
            html += f'</div><div class="step"><div class="t"></div>{render_turn(step["turn"], step.get("after"))}'
        return html
    if k == "check":
        det = f'<div class="detail">{escape(str(step["detail"]))}</div>' if step.get("detail") else ""
        jtag = f'<span class="jtag">judged by {escape(step["judge"])}</span>' if step.get("judge") else ""
        return (f'<div class="card check {"ok" if step["ok"] else "bad"}">{"✓" if step["ok"] else "✗"} '
                f'{escape(step["label"])}{jtag}{det}</div>')
    if k == "warn":
        det = f'<div class="detail">{escape(str(step["detail"]))}</div>' if step.get("detail") else ""
        return f'<div class="card warn">⚠ {escape(step["text"])}{det}</div>'
    if k == "shot":
        img = f'<img loading="lazy" src="{escape(step["path"])}">' if step.get("path") else "<i>screenshot failed</i>"
        return f'<div class="card shot"><div class="cap">{escape(step["caption"])}</div>{img}</div>'
    if k == "action":
        return f'<div class="card action">researcher: <code>{escape(step["text"])}</code></div>'
    if k == "skip":
        return f'<div class="card warn">Skipped: {escape(step["text"])}</div>'
    if k == "error":
        return f'<div class="card error"><div class="who">Scenario error</div><pre>{escape(step["text"])}</pre></div>'
    return f'<div class="card note">{escape(step.get("text", ""))}</div>'


def render_env(turns: list[Turn]) -> str:
    """What the agent had to work with, from Claude Code's init event."""
    init = next((e for t in turns for e in t.raw if e.get("type") == "system" and e.get("subtype") == "init"), None)
    if not init:
        return ""
    def names(xs):
        return ", ".join(x.get("name", str(x)) if isinstance(x, dict) else str(x) for x in xs or []) or "none"
    rows = [("Claude Code", init.get("claude_code_version")), ("model", init.get("model")),
            ("permissions", init.get("permissionMode")), ("tools", names(init.get("tools"))),
            ("skills", names(init.get("skills"))), ("plugins", names(init.get("plugins"))),
            ("MCP servers", names(init.get("mcp_servers"))), ("cwd", init.get("cwd"))]
    dl = "".join(f"<dt>{escape(k)}</dt><dd>{escape(str(v))}</dd>" for k, v in rows if v)
    return f'<details class="card env"><summary><b>Agent environment</b></summary><dl>{dl}</dl></details>'


def status_of(steps: list[dict]) -> str:
    if any(s["kind"] == "skip" for s in steps):
        return "skip"
    if any(s["kind"] == "error" for s in steps):
        return "error"
    if any(s["kind"] == "check" and not s["ok"] for s in steps):
        return "fail"
    return "pass"


def render_report(run_dir: Path, meta: dict, steps: list[dict], setup_log: list[dict]) -> Path:
    turns = [s["turn"] for s in steps if s.get("turn")]
    checks = [s for s in steps if s["kind"] == "check"]
    status = status_of(steps)
    n_ok = sum(c["ok"] for c in checks)
    chips = "".join(f'<span class="chip {"ok" if c["ok"] else "bad"}{" judge" if c.get("judge") else ""}">'
                    f'{escape(c["label"])}</span>' for c in checks)
    n_warn = sum(s["kind"] == "warn" for s in steps)
    stats = [("scenario", meta["scenario"]), ("started", meta["started"]), ("wall", fmt_t(meta["wall"])),
             ("agent time", fmt_t(sum(t.duration for t in turns))), ("cost", f"${sum(t.cost for t in turns):.3f}"),
             ("prompts", len(turns)), ("tool calls", sum(len(t.tools) for t in turns)),
             ("denials", sum(len(t.denials) for t in turns)), ("failing tool calls", sum(len(t.errors) for t in turns)),
             ("checks", f"{n_ok}/{len(checks)}"), ("warnings", n_warn),
             ("model", meta.get("model") or "default"), ("permissions", meta.get("permission_mode") or "default"),
             ("workspace trusted", "yes" if meta.get("trust_workspace", True) else "no"),
             ("researcher approves", meta.get("researcher") or "nothing"),
             ("mendel", meta.get("mendel", ""))]
    stats_html = "".join(f"<span>{escape(k)} <b>{escape(str(v))}</b></span>" for k, v in stats)
    setup_html = "".join(f"<div><code>$ {escape(e['cmd'])}</code> <span class='tmeta'>({e['secs']}s)</span>"
                         + (f"<pre>{escape(clip(e['out'], 4000))}</pre>" if e.get("out") else "") + "</div>"
                         for e in setup_log)
    timeline = "".join(f'<div class="step"><div class="t">{fmt_t(s["t"])}</div>{render_step(s)}</div>' for s in steps)
    vendor = "".join(f"<script>{(VENDOR / f).read_text(encoding='utf-8')}</script>"
                     for f in ("marked.js", "purify.js") if (VENDOR / f).exists())
    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(meta['scenario'])}: {status}</title><style>{CSS}</style></head>
<body><div class="wrap">
<p><a href="../index.html">← all tests</a></p>
<header class="run">
  <h1>{escape(meta['title'])} <span class="badge {status}">{status.upper()}</span></h1>
  <p class="desc">{escape(meta.get('description') or '')}</p>
  <div class="stats">{stats_html}</div>
  <div class="checks">{chips}</div>
</header>
{render_env(turns)}
<details class="card setup"><summary><b>Clean room setup</b> <span class="tmeta">{escape(meta.get('room', ''))}</span></summary>{setup_html}</details>
<p style="font-size:12px;color:var(--muted)">Tool calls: <a href="#" id="expand" onclick="return false">expand all</a> · <a href="#" id="collapse" onclick="return false">collapse all</a>
 · raw events: <a href="transcript.jsonl">transcript.jsonl</a> · files the run left: <a href="project/">project/</a></p>
<div class="timeline">{timeline}</div>
</div>
<div id="lb"><img alt=""></div>
{vendor}<script>{JS}</script>
</body></html>"""
    out = run_dir / "report.html"
    out.write_text(html, encoding="utf-8")
    summary = {"status": status, "checks": f"{n_ok}/{len(checks)}",
               "cost": round(sum(t.cost for t in turns), 4), "wall": round(meta["wall"], 1),
               **{k: meta.get(k) for k in ("scenario", "title", "description", "started", "model")}}
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return out


def scenario_doc(name: str) -> str:
    """A scenario's docstring, read without running it (for runs recorded before summaries had it)."""
    import ast
    f = Path(__file__).resolve().parent / "scenarios" / f"{name}.py"
    try:
        return ast.get_docstring(ast.parse(f.read_text(encoding="utf-8"))) or ""
    except (OSError, SyntaxError):
        return ""


def runs_by_scenario(runs_root: Path) -> dict[str, list[tuple[Path, dict]]]:
    """Run folders with a summary, grouped by scenario, newest first."""
    by: dict[str, list[tuple[Path, dict]]] = {}
    if runs_root.exists():
        for d in sorted((p for p in runs_root.iterdir() if (p / "summary.json").exists()), reverse=True):
            s = json.loads((d / "summary.json").read_text(encoding="utf-8"))
            by.setdefault(s["scenario"], []).append((d, s))
    return by


def render_index(runs_root: Path) -> Path:
    """The "All tests" page: one row per test, showing its latest run.

    Older runs are pruned after each `run` (see __main__), so whatever else is here came from the
    same `--repeat` batch and shows as a pass rate on the test's row."""
    rows = []
    for name, runs in sorted(runs_by_scenario(runs_root).items()):
        d, s = runs[0]
        desc = (s.get("description") or scenario_doc(name)).split("\n\n")[0].replace("\n", " ")
        counted = [r for _, r in runs if r["status"] != "skip"]
        batch = (f'<div class="tmeta">{sum(r["status"] == "pass" for r in counted)}/{len(counted)} runs in the '
                 f'latest batch passed: ' + " ".join(f'<a href="{escape(x.name)}/report.html">{i + 1}</a>'
                                                    for i, (x, _) in enumerate(reversed(runs))) + "</div>"
                 if len(runs) > 1 else "")
        rows.append(f'<tr><td><a href="{escape(d.name)}/report.html"><b>{escape(s.get("title") or name)}</b></a>'
                    f'<div class="tmeta">{escape(name)}</div>{batch}</td>'
                    f'<td class="desc">{escape(desc)}</td>'
                    f'<td><span class="badge {s["status"]}">{s["status"].upper()}</span></td>'
                    f'<td>{escape(s["checks"])}</td><td>{escape(s.get("started") or "")}</td>'
                    f'<td>{fmt_t(s["wall"])}</td><td>${s["cost"]:.3f}</td><td>{escape(s.get("model") or "default")}</td></tr>')
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Mendel agent tests</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>{CSS} td.desc {{ color: var(--muted); max-width: 420px; }}</style></head><body><div class="wrap">
<h1 style="font-size:20px">Mendel agent tests</h1>
<p class="tmeta">Each test runs a real Claude agent against a fresh install of Mendel. The latest run of each is shown;
open one to see the conversation, every tool call, and the researcher's screen along the way.</p>
<table class="runs"><tr><th>test</th><th>what it checks</th><th>status</th><th>checks</th><th>last run</th><th>wall</th><th>cost</th><th>model</th></tr>
{''.join(rows)}</table></div></body></html>"""
    out = runs_root / "index.html"
    out.write_text(html, encoding="utf-8")
    return out
