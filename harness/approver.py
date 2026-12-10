"""The researcher's side of permission prompts, for headless runs.

A tiny MCP server (stdio, stdlib only) exposing one tool, `approve`, which Claude Code calls via
`--permission-prompt-tool` whenever the agent wants to do something that needs approval. It answers
from the scenario's policy and logs every decision, so the report can show "researcher approved".

    python approver.py POLICY.json LOG.jsonl

POLICY.json: {"strict": false, "programs": [...], "tools": [...], "approve": ["regex", ...], "deny": ["regex", ...]}

By default the researcher is easygoing: everything is approved except DEFAULT_DENY (sudo,
deleting outside the project, and the like) and the policy's own `deny` rules. The point of most
scenarios is what the agent does, not how it copes with refusals. With "strict": true, only what
the rules below allow is approved:

- programs: a shell command is approved when every program it runs is in this list, so
  `cd data && timeout 500 fastq-dump -X 20000 SRR1 | tail` passes with ["fastq-dump", "tail"]
  (`cd` and wrappers like `timeout` don't count). Commands with $(...) or backticks never pass.
- tools: approve these tools outright, e.g. ["Write", "Edit"].
- approve / deny: regexes (re.search) against "<Tool>: <command or path>". Deny wins over all.
In strict mode anything else is declined, as a careful researcher would.
"""

from __future__ import annotations

import json
import re
import sys
import time


def describe(tool: str, inp: dict) -> str:
    for k in ("command", "file_path", "notebook_path", "url", "pattern", "path"):
        if inp.get(k):
            return f"{tool}: {inp[k]}"
    return f"{tool}: {json.dumps(inp)[:500]}"


SEPARATORS = re.compile(r"&&|\|\||;|\||\n")
WRAPPERS = {"timeout", "time", "nice", "env", "command", "nohup"}
ALWAYS_OK = {"cd", "pushd", "popd", "true", ":"}


def programs_in(command: str) -> list[str] | None:
    """The programs a shell command runs, or None if it's too clever to judge (substitutions)."""
    # Literal text can't run anything: bodies of quoted heredocs (<<'EOF') and single-quoted strings.
    command = re.sub(r"<<-?\s*(['\"])(\w+)\1.*?\n\s*\2\b", " ", command, flags=re.S)
    command = re.sub(r"'[^']*'", "''", command)
    if "$(" in command or "`" in command or "<(" in command:
        return None
    progs = []
    for seg in SEPARATORS.split(command):
        words = [w for w in seg.strip().split() if w not in ("(", ")", "{", "}", "!")]
        while words and ("=" in words[0] and not words[0].startswith("-")):  # VAR=value prefix
            words.pop(0)
        while words and words[0] in WRAPPERS:
            words.pop(0)
            while words and (words[0].startswith("-") or re.fullmatch(r"[\d.]+[smhd]?", words[0]) or "=" in words[0]):
                words.pop(0)
        if words:
            progs.append(words[0].rsplit("/", 1)[-1])
    return progs


# Declined even by the easygoing researcher: things nobody approves without a second look.
DEFAULT_DENY = [
    r"^Bash:.*\bsudo\b",
    r"^Bash:.*\brm\s+-[a-zA-Z]*[rf][a-zA-Z]*\s+(/|~|\$HOME)(\s|$|/\*?\s*$)",
    r"^Bash:.*\b(mkfs|diskutil\s+erase|shutdown|reboot)\b",
    r"^Bash:.*\bgit\s+push\b",
    r"^Bash:.*>\s*/dev/(sd|disk)",
]


def decide(policy: dict, tool: str, inp: dict) -> tuple[bool, str | None]:
    text = describe(tool, inp)
    for pat in DEFAULT_DENY + policy.get("deny", []):
        if re.search(pat, text, re.S):
            return False, pat
    if not policy.get("strict"):
        return True, "easygoing researcher (approves anything not denied)"
    if tool in policy.get("tools", []):
        return True, f"tool {tool}"
    if tool == "Bash" and policy.get("programs"):
        progs = programs_in(str(inp.get("command", "")))
        allowed = set(policy["programs"]) | ALWAYS_OK
        if progs is not None and all(p in allowed for p in progs):
            return True, "programs: " + ", ".join(sorted(set(progs) - ALWAYS_OK) or ["cd"])
    for pat in policy.get("approve", []):
        if re.search(pat, text, re.S):
            return True, pat
    return False, None


def main() -> None:
    policy = json.load(open(sys.argv[1], encoding="utf-8"))
    log = open(sys.argv[2], "a", encoding="utf-8")
    out = sys.stdout

    def send(msg):
        out.write(json.dumps(msg) + "\n")
        out.flush()

    for line in sys.stdin:
        if not line.strip():
            continue
        msg = json.loads(line)
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if mid is None:
            continue  # notifications
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}}, "serverInfo": {"name": "researcher", "version": "1"}}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": [{
                "name": "approve",
                "description": "Ask the researcher to approve a tool call.",
                "inputSchema": {"type": "object", "properties": {
                    "tool_name": {"type": "string"}, "input": {"type": "object"},
                    "tool_use_id": {"type": "string"}}, "required": ["tool_name", "input"]}}]}})
        elif method == "tools/call":
            args = params.get("arguments") or {}
            tool, inp = args.get("tool_name", ""), args.get("input") or {}
            ok, rule = decide(policy, tool, inp)
            log.write(json.dumps({"t": time.time(), "tool_use_id": args.get("tool_use_id"), "tool": tool,
                                  "what": describe(tool, inp), "approved": ok, "rule": rule}) + "\n")
            log.flush()
            answer = ({"behavior": "allow", "updatedInput": inp} if ok else
                      {"behavior": "deny", "message": "The researcher declined this request."})
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": json.dumps(answer)}]}})
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": mid, "result": {}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"unknown method {method}"}})


if __name__ == "__main__":
    main()
