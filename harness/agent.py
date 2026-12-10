"""Drive Claude Code headlessly (`claude -p --output-format stream-json`) and turn its event stream into turns.

Each `prompt` is one `claude -p` process; later prompts `--resume` the same session, so a
scenario reads like one conversation. The agent only gets the project's own settings
(`--setting-sources project,local`, `--strict-mcp-config`): what `mendel init` set up, not
the developer's personal config.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


@dataclass
class AgentOptions:
    model: str | None = None
    permission_mode: str | None = None          # None = Claude Code's default (asks; nobody answers, so denied)
    allowed_tools: list[str] = field(default_factory=list)  # on top of the project's .claude/settings.json
    disallowed_tools: list[str] = field(default_factory=list)
    append_system_prompt: str | None = None
    max_budget_usd: float | None = 5.0          # per turn
    timeout: float = 900                        # seconds per turn
    # Claude Code ignores a project's permissions.allow until someone accepts the workspace trust
    # dialog, which never appears headless. True = act as if the researcher accepted it, by passing
    # the project's allow rules on the command line (we don't touch ~/.claude.json).
    trust_workspace: bool = True
    # How the researcher answers permission prompts (see harness/approver.py). Empty = easygoing:
    # approve everything except plainly dangerous commands (still logged, so the report shows what
    # was asked). {"strict": True, "programs": [...], "tools": [...], "approve": [regex], "deny": [regex]}
    # approves only what the rules allow.
    researcher: dict = field(default_factory=dict)
    claude: str = "claude"

    def merged(self, **over) -> "AgentOptions":
        d = dict(self.__dict__)
        d.update({k: v for k, v in over.items() if v is not None})
        return AgentOptions(**d)


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict
    t: float                      # seconds since the turn started
    sub: bool = False             # made by a subagent
    output: str = ""
    is_error: bool = False
    t_done: float | None = None
    denied: str | None = None     # permission-denial reason
    approval: dict | None = None  # the researcher's answer if they were asked: {"approved", "rule"}
    frame: str | None = None      # screenshot of the workspace right after (path relative to the run dir)

    @property
    def summary(self) -> str:
        i = self.input
        for k in ("command", "file_path", "notebook_path", "pattern", "url", "query", "description", "skill", "prompt"):
            if i.get(k):
                return str(i[k])
        return json.dumps(i)[:200]

    @property
    def command(self) -> str:
        return str(self.input.get("command", "")) if self.name in ("Bash", "PowerShell") else ""


@dataclass
class Turn:
    prompt: str
    session_id: str
    started: float = field(default_factory=time.time)
    ended: float | None = None
    items: list = field(default_factory=list)   # ("text", str, t) or ("tool", ToolCall)
    result: dict = field(default_factory=dict)
    stderr: str = ""
    exit_code: int | None = None
    timed_out: bool = False
    raw: list[dict] = field(default_factory=list)

    # ---- for assertions ----
    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and self.result.get("subtype") == "success" \
            and not self.result.get("is_error")

    @property
    def text(self) -> str:
        """Everything the agent said to the user this turn."""
        return "\n\n".join(x[1] for x in self.items if x[0] == "text")

    @property
    def reply(self) -> str:
        """The final message (what the user reads last)."""
        return self.result.get("result") or (self.texts[-1] if self.texts else "")

    @property
    def texts(self) -> list[str]:
        return [x[1] for x in self.items if x[0] == "text"]

    @property
    def tools(self) -> list[ToolCall]:
        return [x[1] for x in self.items if x[0] == "tool"]

    @property
    def commands(self) -> list[str]:
        return [c.command for c in self.tools if c.command]

    @property
    def denials(self) -> list[ToolCall]:
        return [c for c in self.tools if c.denied]

    @property
    def approvals(self) -> list[ToolCall]:
        """Tool calls the researcher was asked about (approved or not)."""
        return [c for c in self.tools if c.approval]

    @property
    def errors(self) -> list[ToolCall]:
        return [c for c in self.tools if c.is_error and not c.denied]

    def used(self, substring: str) -> bool:
        """Did any shell command contain this text? e.g. turn.used("mendel add")"""
        return any(substring in c for c in self.commands)

    def used_tool(self, name: str) -> bool:
        return any(c.name == name for c in self.tools)

    @property
    def cost(self) -> float:
        return float(self.result.get("total_cost_usd") or 0)

    @property
    def duration(self) -> float:
        """Wall-clock seconds the user waited for this turn."""
        return round((self.ended or time.time()) - self.started, 1)


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if b.get("type") == "text":
                parts.append(b.get("text", ""))
            elif b.get("type") == "image":
                parts.append("[image]")
        return "\n".join(parts)
    return json.dumps(content)


class TurnBuilder:
    """Folds stream-json events into a Turn. Calls on_tool_done(call) when a tool result arrives."""

    def __init__(self, turn: Turn, on_tool_done: Callable[[ToolCall], None] | None = None):
        self.turn = turn
        self.calls: dict[str, ToolCall] = {}
        self.on_tool_done = on_tool_done

    def now(self) -> float:
        return round(time.time() - self.turn.started, 2)

    def feed(self, ev: dict) -> None:
        self.turn.raw.append(ev)
        typ = ev.get("type")
        sub = ev.get("parent_tool_use_id") is not None
        if typ == "assistant":
            for b in ev.get("message", {}).get("content", []):
                if b.get("type") == "text" and b.get("text", "").strip() and not sub:
                    self.turn.items.append(("text", b["text"], self.now()))
                elif b.get("type") == "tool_use":
                    c = ToolCall(id=b["id"], name=b["name"], input=b.get("input") or {}, t=self.now(), sub=sub)
                    self.calls[c.id] = c
                    self.turn.items.append(("tool", c))
        elif typ == "user":
            content = ev.get("message", {}).get("content", [])
            for b in content if isinstance(content, list) else []:
                if b.get("type") == "tool_result" and b.get("tool_use_id") in self.calls:
                    c = self.calls[b["tool_use_id"]]
                    c.output = _result_text(b.get("content"))
                    c.is_error = bool(b.get("is_error"))
                    c.t_done = self.now()
                    if self.on_tool_done:
                        self.on_tool_done(c)
        elif typ == "system" and ev.get("subtype") == "permission_denied":
            c = self.calls.get(ev.get("tool_use_id"))
            if c:
                c.denied = ev.get("decision_reason") or "denied"
        elif typ == "system" and ev.get("subtype") == "init":
            self.turn.session_id = ev.get("session_id", self.turn.session_id)
        elif typ == "result":
            self.turn.result = ev


def project_allow_rules(cwd: Path) -> list[str]:
    rules = []
    for name in ("settings.json", "settings.local.json"):
        f = Path(cwd) / ".claude" / name
        if f.exists():
            try:
                rules += json.loads(f.read_text(encoding="utf-8")).get("permissions", {}).get("allow", [])
            except (json.JSONDecodeError, AttributeError):
                pass
    return rules


APPROVER = Path(__file__).resolve().parent / "approver.py"


def allowed_programs(rules: list[str]) -> list[str]:
    """Programs that Bash allow rules like `Bash(mendel:*)` or `Bash(git status *)` trust outright."""
    import re
    return [m.group(1) for r in rules if (m := re.fullmatch(r"Bash\(([\w.+-]+)(?::\*| \*)\)", r))]


def approver_args(opts: AgentOptions, work: Path, cwd: Path | None = None) -> tuple[list[str], Path]:
    """CLI args that route permission prompts to the researcher policy; returns (args, log path).

    Programs the project already pre-approves (e.g. `mendel`, from `mendel init`) count as trusted,
    so a compound command like `mkdir x && mendel add ...` isn't declined just for mentioning them."""
    import sys
    work.mkdir(parents=True, exist_ok=True)
    policy, log = work / "researcher_policy.json", work / "approvals.jsonl"
    pol = dict(opts.researcher)
    rules = opts.allowed_tools + (project_allow_rules(cwd) if cwd and opts.trust_workspace else [])
    pre = [p for p in allowed_programs(rules) if p not in pol.get("programs", [])]
    if pre:
        pol["programs"] = list(pol.get("programs", [])) + pre
    policy.write_text(json.dumps(pol, indent=1), encoding="utf-8")
    cfg = {"mcpServers": {"researcher": {"command": sys.executable,
                                          "args": [str(APPROVER), str(policy), str(log)]}}}
    return (["--mcp-config", json.dumps(cfg), "--permission-prompts", "host",
             "--permission-prompt-tool", "mcp__researcher__approve"], log)


def apply_approvals(turn: Turn, log: Path) -> None:
    """Attach the researcher's answers to the tool calls they were about."""
    if not log.exists():
        return
    calls = {c.id: c for c in turn.tools}
    for line in log.read_text(encoding="utf-8").splitlines():
        a = json.loads(line)
        c = calls.get(a.get("tool_use_id"))
        if c:
            c.approval = {"approved": a["approved"], "rule": a.get("rule")}
            if not a["approved"]:
                c.denied = c.denied or (f"researcher declined (rule: {a['rule']})" if a.get("rule")
                                        else "researcher declined: no rule in the scenario's policy allows it")


def run_turn(prompt: str, cwd: Path, env: dict, opts: AgentOptions, session_id: str | None,
             on_tool_done: Callable[[ToolCall], None] | None = None, work: Path | None = None) -> Turn:
    """One user message to the agent. session_id=None starts a new conversation.

    work: where the researcher policy and approvals log go (default: a temp dir)."""
    import tempfile
    claude = shutil.which(opts.claude, path=env.get("PATH")) or opts.claude
    resume = session_id is not None
    sid = session_id or str(uuid.uuid4())
    work = work or Path(tempfile.mkdtemp(prefix="mendel-turn-"))
    researcher, approvals = approver_args(opts, work, cwd)
    cmd = [claude, "-p", prompt, "--output-format", "stream-json", "--verbose",
           "--setting-sources", "project,local", "--strict-mcp-config", *researcher]
    cmd += ["--resume", sid] if resume else ["--session-id", sid]
    if opts.model:
        cmd += ["--model", opts.model]
    if opts.permission_mode:
        cmd += ["--permission-mode", opts.permission_mode]
    allowed = list(opts.allowed_tools)
    if opts.trust_workspace:
        allowed += [r for r in project_allow_rules(cwd) if r not in allowed]
    if allowed:
        cmd += ["--allowedTools", *allowed]
    if opts.disallowed_tools:
        cmd += ["--disallowedTools", *opts.disallowed_tools]
    if opts.append_system_prompt:
        cmd += ["--append-system-prompt", opts.append_system_prompt]
    if opts.max_budget_usd:
        cmd += ["--max-budget-usd", str(opts.max_budget_usd)]

    turn = Turn(prompt=prompt, session_id=sid)
    builder = TurnBuilder(turn, on_tool_done)
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", bufsize=1)
    err: list[str] = []
    threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True).start()

    def watchdog():
        if proc.poll() is None:
            turn.timed_out = True
            proc.kill()
    timer = threading.Timer(opts.timeout, watchdog)
    timer.start()
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                err.append(line + "\n")
                continue
            builder.feed(ev)
        turn.exit_code = proc.wait()
    finally:
        timer.cancel()
    turn.ended = time.time()
    turn.stderr = "".join(err).strip()
    apply_approvals(turn, approvals)
    return turn


JUDGE_SCHEMA = json.dumps({"type": "object", "required": ["pass", "reason"],
                           "properties": {"pass": {"type": "boolean"}, "reason": {"type": "string"}}})


def judge(question: str, evidence: str, env: dict, model: str = "haiku", claude: str = "claude",
          timeout: float = 180) -> tuple[bool, str, float]:
    """Ask a model a yes/no question about the run. Returns (passed, reason, cost).

    No tools, no settings, no session saved: the model only sees the evidence we hand it.
    """
    import tempfile
    prompt = ("You are grading a test run of an AI research assistant working in a shared notebook "
              "workbench with a researcher. Read the evidence, then answer the question strictly: "
              "pass only if the evidence clearly shows it. Give a one or two sentence reason that "
              "cites what you saw.\n\nQUESTION: " + question + "\n\n<evidence>\n" + evidence + "\n</evidence>")
    cmd = [shutil.which(claude, path=env.get("PATH")) or claude, "-p", "--output-format", "json",
           "--tools", "", "--strict-mcp-config", "--no-session-persistence", "--model", model,
           "--json-schema", JUDGE_SCHEMA]
    with tempfile.TemporaryDirectory(prefix="mendel-judge-") as cwd:
        try:
            p = subprocess.run(cmd, input=prompt, cwd=cwd, env=env, capture_output=True, text=True,
                               encoding="utf-8", timeout=timeout)
        except subprocess.TimeoutExpired:
            return False, "judge timed out", 0.0
    try:
        res = json.loads(p.stdout)
        verdict = res.get("structured_output") or json.loads(res.get("result") or "{}")
        return bool(verdict["pass"]), str(verdict.get("reason", "")), float(res.get("total_cost_usd") or 0)
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
        return False, f"judge gave no verdict: {(p.stdout or p.stderr)[-500:]}", 0.0
