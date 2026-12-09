"""What a scenario script gets: talk to the agent, look at the workspace, and assert.

    def run(s: Session):
        t = s.prompt("Plot sin(x) in plots/sine.ipynb and show it to me")
        s.check(t.used("mendel add"), "agent added cells with the CLI")
        s.check(s.notebook("plots/sine.ipynb").has_image(), "notebook has a plot")
        s.screenshot("Final notebook", tall=True)

`check` records a pass/fail and carries on; `require` stops the scenario on failure.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import traceback
import urllib.error
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from .agent import AgentOptions, ToolCall, Turn, judge, run_turn
from .cleanroom import CleanRoom


# CLI commands that can change what the researcher sees (read-only ones like cat/ls/status don't).
MUTATING = re.compile(r"\bmendel\s+(?:--url\s+\S+\s+)?(?:new|add|edit|rm|mv|run|show|interrupt|restart)\b")


class StopScenario(Exception):
    pass


class SkipScenario(Exception):
    """Raise (or return a reason from the scenario's requires()) when the run can't happen here."""


def cell_source(cell: dict) -> str:
    s = cell.get("source", "")
    return "".join(s) if isinstance(s, list) else s


@dataclass
class Notebook:
    """A notebook as the server has it right now (live model, including outputs)."""
    path: str
    data: dict

    @property
    def cells(self) -> list[dict]:
        return self.data["notebook"]["cells"]

    @property
    def code_cells(self) -> list[dict]:
        return [c for c in self.cells if c["cell_type"] == "code"]

    @property
    def markdown_cells(self) -> list[dict]:
        return [c for c in self.cells if c["cell_type"] == "markdown"]

    @property
    def source(self) -> str:
        return "\n\n".join(cell_source(c) for c in self.cells)

    def outputs(self, kind: str | None = None) -> list[dict]:
        return [o for c in self.code_cells for o in c.get("outputs", []) if kind is None or o.get("output_type") == kind]

    def has_image(self) -> bool:
        return any(m.startswith("image/") for o in self.outputs() for m in o.get("data", {}))

    @property
    def errors(self) -> list[dict]:
        return self.outputs("error")

    @property
    def output_text(self) -> str:
        parts = []
        for o in self.outputs():
            if o.get("output_type") == "stream":
                t = o.get("text", "")
                parts.append("".join(t) if isinstance(t, list) else t)
            elif "text/plain" in o.get("data", {}):
                t = o["data"]["text/plain"]
                parts.append("".join(t) if isinstance(t, list) else t)
        return "\n".join(parts)

    @property
    def all_ran(self) -> bool:
        return all(c.get("execution_count") for c in self.code_cells if cell_source(c).strip())


def slug(text: str, n: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:n] or "shot"


class Session:
    def __init__(self, room: CleanRoom, run_dir: Path, page, agent: AgentOptions):
        self.room = room
        self.run_dir = run_dir
        self.page = page                 # Playwright Page: the researcher's browser tab
        self.agent = agent
        self.steps: list[dict] = []
        self.turns: list[Turn] = []
        self.session_id: str | None = None
        self.t0 = time.time()
        self._shots = 0
        self._last_frame_hash: str | None = None
        (run_dir / "shots").mkdir(parents=True, exist_ok=True)

    # ---------- bookkeeping ----------
    def _step(self, kind: str, **kw) -> dict:
        step = {"kind": kind, "t": round(time.time() - self.t0, 1), **kw}
        self.steps.append(step)
        return step

    def note(self, text: str) -> None:
        """A line of narration in the report."""
        self._step("note", text=text)

    @property
    def project(self) -> Path:
        return self.room.project

    # ---------- the agent ----------
    def prompt(self, text: str, frames: bool = True, **agent_overrides) -> Turn:
        """Send the researcher's message to the agent and wait for it to finish its turn.

        frames=True screenshots the workspace after each tool call that could change it.
        agent_overrides: model=, permission_mode=, allowed_tools=, ... for this turn only.
        """
        opts = self.agent.merged(**agent_overrides)
        step = self._step("prompt", text=text)
        print(f"  » {text[:90]}")

        def on_tool(call: ToolCall):
            label = call.summary.splitlines()[0][:100] if call.summary else ""
            asked = self._approval(call.id)
            mark = "" if asked is None else ("  [researcher approved]" if asked else "  [researcher declined]")
            print(f"    · {call.name}: {label}" + (mark or ("  [denied]" if call.denied else "")))
            if frames and self.page and self._touches_workspace(call):
                time.sleep(0.6)  # let the websocket update land
                call.frame = self._capture(f"after {call.name}", dedupe=True)

        turn = run_turn(text, self.project, self.room.env, opts, self.session_id, on_tool, work=self.run_dir)
        self.session_id = turn.session_id
        self.turns.append(turn)
        step["turn"] = turn
        with open(self.run_dir / "transcript.jsonl", "a", encoding="utf-8") as f:
            for ev in turn.raw:
                f.write(json.dumps(ev) + "\n")
        if turn.errors:
            self._step("warn", text=f"the agent hit {len(turn.errors)} failing tool call(s) this turn",
                       detail="\n\n".join(f"{c.name}: {c.summary.splitlines()[0][:160] if c.summary else ''}\n"
                                           f"  → {c.output.strip().splitlines()[-1][:300] if c.output.strip() else ''}"
                                           for c in turn.errors))
        status = "ok" if turn.ok else ("timed out" if turn.timed_out else "failed")
        print(f"    ⤷ {status} in {turn.duration:.0f}s, ${turn.cost:.3f}, {len(turn.tools)} tool calls")
        if frames and self.page:
            step["after"] = self._capture("end of turn", dedupe=True)
        return turn

    def _approval(self, tool_use_id: str) -> bool | None:
        log = self.run_dir / "approvals.jsonl"
        if log.exists():
            for line in log.read_text(encoding="utf-8").splitlines():
                a = json.loads(line)
                if a.get("tool_use_id") == tool_use_id:
                    return a["approved"]
        return None

    @staticmethod
    def _touches_workspace(call: ToolCall) -> bool:
        if call.command:
            return bool(MUTATING.search(call.command))
        return call.name in ("Write", "Edit", "NotebookEdit") and ".ipynb" in call.summary

    # ---------- asserts ----------
    def check(self, cond, label: str, detail: str | None = None) -> bool:
        ok = bool(cond)
        self._step("check", ok=ok, label=label, detail=detail)
        print(f"    {'✓' if ok else '✗'} {label}")
        return ok

    def require(self, cond, label: str, detail: str | None = None) -> None:
        if not self.check(cond, label, detail):
            raise StopScenario(label)

    def judge(self, question: str, model: str = "haiku") -> bool:
        """A check graded by a model reading the run so far: for behaviour plain asserts can't see,
        e.g. s.judge("Did the agent explain each step before running it?")."""
        ok, reason, cost = judge(question, self.evidence(), self.room.env, model=model, claude=self.agent.claude)
        self._step("check", ok=ok, label=question, detail=reason, judge=f"{model}, ${cost:.4f}")
        print(f"    {'✓' if ok else '✗'} [judge] {question}")
        return ok

    def evidence(self, limit: int = 60000) -> str:
        """The run as text: the conversation, tool calls (outputs trimmed), and each notebook's final cells."""
        out = []
        for t in self.turns:
            out.append(f"RESEARCHER: {t.prompt}")
            for item in t.items:
                if item[0] == "text":
                    out.append(f"AGENT: {item[1]}")
                else:
                    c = item[1]
                    res = "DENIED" if c.denied else ("ERROR: " if c.is_error else "") + c.output.strip()[:800]
                    out.append(f"AGENT TOOL {c.name}: {(c.command or c.summary)[:1500]}\n  result: {res}")
        for path in self.notebooks():
            nb = self.notebook(path)
            if nb:
                out.append(f"\nFINAL NOTEBOOK {path}:")
                for i, c in enumerate(nb.cells):
                    out.append(f"[{i} {c['cell_type']}] {cell_source(c)[:1500]}")
                if nb.output_text:
                    out.append(f"(outputs) {nb.output_text[:2000]}")
        text = "\n".join(out)
        return text if len(text) <= limit else text[:limit // 2] + "\n…(trimmed)…\n" + text[-limit // 2:]

    def final_checks(self) -> None:
        """Checks every scenario gets at the end (turn off with AUTO_CHECKS = False in the scenario)."""
        self._step("note", text="automatic checks")
        leaks, errors = [], []
        for path in self.notebooks():
            nb = self.notebook(path)
            if not nb:
                continue
            if str(self.room.base) in nb.source:
                leaks.append(path)
            errors += [f"{path}: {o.get('ename')}: {o.get('evalue', '')[:200]}" for o in nb.errors]
        self.check(not leaks, "notebooks don't hard-code this machine's paths",
                   ("absolute clean-room paths in: " + ", ".join(leaks)) if leaks else None)
        self.check(not errors, "no error outputs left in any notebook", "\n".join(errors) or None)

    # ---------- the workspace (server state) ----------
    def notebooks(self) -> list[str]:
        return [n["path"] for n in self.room.api("GET", "/api/notebooks")["notebooks"]]

    def notebook(self, path: str) -> Notebook | None:
        try:
            return Notebook(path, self.room.api("GET", "/api/notebooks/" + urllib.parse.quote(path)))
        except urllib.error.HTTPError:
            return None

    def api(self, method: str, route: str, body: dict | None = None):
        """Act as the researcher through the REST API (e.g. pre-create a notebook)."""
        return self.room.api(method, route, body)

    def file(self, rel: str) -> Path:
        return self.project / rel

    # ---------- the researcher's browser ----------
    def open(self, notebook: str | None = None) -> None:
        """Navigate the researcher's tab to the workbench (optionally to a notebook)."""
        self._step("action", text=f"open {notebook or 'workbench'}")
        self.page.goto(self.room.url + "/" + (f"#/{notebook}" if notebook else ""))
        self.page.wait_for_function("document.querySelector('#conn').classList.contains('up')", timeout=15000)
        if notebook:
            self.page.wait_for_selector(".cell", timeout=15000)

    def click(self, selector: str) -> None:
        self._step("action", text=f"click {selector}")
        self.page.click(selector)

    def type(self, text: str) -> None:
        self._step("action", text=f"type {text!r}")
        self.page.keyboard.type(text)

    def press(self, key: str) -> None:
        self._step("action", text=f"press {key}")
        self.page.keyboard.press(key)

    def wait_for(self, selector: str, timeout: float = 30) -> None:
        self.page.wait_for_selector(selector, timeout=timeout * 1000)

    def wait_idle(self, timeout: float = 60) -> None:
        """Wait until the open notebook's kernel is idle."""
        self.page.wait_for_function("!document.querySelector('#kernel') || !document.querySelector('#kernel').classList.contains('busy')",
                                    timeout=timeout * 1000)

    def screenshot(self, caption: str, tall: bool = False) -> str:
        """Screenshot the researcher's screen. tall=True grows the window to fit the whole notebook."""
        rel = self._capture(caption, tall=tall)
        self._step("shot", caption=caption, path=rel)
        return rel

    def view_file(self, rel: str, caption: str, height: int = 1400) -> str | None:
        """Screenshot a project file (e.g. an HTML report) as the researcher would see it in a new tab."""
        self._step("action", text=f"open /files/{rel} in a new tab")
        page = self.page.context.new_page()
        try:
            page.set_viewport_size({"width": self.page.viewport_size["width"], "height": height})
            page.goto(f"{self.room.url}/files/{urllib.parse.quote(rel)}", wait_until="networkidle")
            page.wait_for_timeout(1500)  # let report JS draw its plots
            self._shots += 1
            out = f"shots/{self._shots:03d}-{slug(caption)}.png"
            page.screenshot(path=str(self.run_dir / out))
        except Exception as e:
            self._step("note", text=f"couldn't open {rel}: {e}")
            out = None
        finally:
            page.close()
        self._step("shot", caption=caption, path=out)
        return out

    def _capture(self, caption: str, tall: bool = False, dedupe: bool = False) -> str | None:
        page = self.page
        vp = page.viewport_size
        try:
            if tall:
                extra = page.evaluate("(() => { const n = document.querySelector('#notebook');"
                                      " return n ? n.scrollHeight - n.clientHeight : 0 })()")
                if extra > 0:
                    page.set_viewport_size({"width": vp["width"], "height": min(vp["height"] + extra, 8000)})
                    time.sleep(0.3)
            png = page.screenshot()
        except Exception as e:  # never let a screenshot kill the run
            self._step("note", text=f"screenshot failed: {e}")
            return None
        finally:
            if tall:
                page.set_viewport_size(vp)
        digest = hashlib.sha1(png).hexdigest()
        if dedupe and digest == self._last_frame_hash:
            return None
        self._last_frame_hash = digest
        self._shots += 1
        rel = f"shots/{self._shots:03d}-{slug(caption)}.png"
        (self.run_dir / rel).write_bytes(png)
        return rel

    def fail(self, exc: BaseException) -> None:
        if isinstance(exc, SkipScenario):
            self._step("skip", text=str(exc))
        elif isinstance(exc, StopScenario):
            self._step("note", text=f"stopped: required check failed ({exc})")
        else:
            self._step("error", text="".join(traceback.format_exception(exc)))
