"""Update checks: is a newer mendel released, and are a project's agent files current?

Releases are git tags `vX.Y.Z` on the repo mendel is installed from (it isn't on
PyPI). `git ls-remote` reuses whatever git credentials the install needed.

Only the workbench server (`mendel serve`) and an explicit `mendel check-update`
touch the network. The server refreshes ~/.mendel/update-check.json about once a
day; ordinary CLI commands and the SessionStart hook only read that cache, so
they never pause. Network failures are silent; MENDEL_NO_UPDATE_CHECK=1 turns
all of it off.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

REPO = "https://github.com/LenzLab/mendel-agent"
UPGRADE_CMD = "uv tool upgrade mendel-agent"
CHECK_EVERY = 24 * 3600
TIMEOUT = 4
STAMP = re.compile(r"<!-- mendel-agent v([0-9][0-9A-Za-z.\-+]*) -->")


def installed_version() -> str:
    try:
        from importlib.metadata import version
        return version("mendel-agent")
    except Exception:
        from . import __version__
        return __version__


def parse(v: str) -> tuple:
    """'1.2.10' -> (1, 2, 10); non-numeric parts sort as 0 (good enough for X.Y.Z tags)."""
    return tuple(int(p) if p.isdigit() else 0 for p in re.split(r"[.\-+]", v.lstrip("v"))[:3])


def newer(a: str, b: str) -> bool:
    return parse(a) > parse(b)


def disabled() -> bool:
    return os.environ.get("MENDEL_NO_UPDATE_CHECK", "").strip() not in ("", "0")


def cache_file() -> Path:
    return Path(os.environ.get("MENDEL_HOME") or Path.home() / ".mendel") / "update-check.json"


def fetch_latest() -> str | None:
    """Highest vX.Y.Z tag on the repo, or None if git is missing / offline / no access."""
    try:
        out = subprocess.run(
            ["git", "ls-remote", "--tags", "--refs", REPO],
            capture_output=True, text=True, timeout=TIMEOUT,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "SSH_ASKPASS": ""},
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    tags = re.findall(r"refs/tags/v(\d+\.\d+\.\d+)$", out.stdout, re.M)
    return max(tags, key=parse) if tags else None


def read_cache() -> dict:
    try:
        return json.loads(cache_file().read_text())
    except Exception:
        return {}


def write_cache(data: dict) -> None:
    try:
        f = cache_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(data))
    except OSError:
        pass


def refresh() -> str | None:
    """Ask the repo for the latest release now and cache it (keeps the old answer if offline)."""
    cached = read_cache()
    latest = fetch_latest() or cached.get("latest")
    write_cache({**cached, "checked": time.time(), "latest": latest})
    return latest


def refresh_if_stale() -> None:
    """For the server's background loop."""
    if not disabled() and time.time() - read_cache().get("checked", 0) >= CHECK_EVERY:
        refresh()


def find_project(start: Path | None = None) -> Path | None:
    here = (start or Path.cwd()).resolve()
    for d in [here, *here.parents]:
        if (d / ".mendel" / "AGENTS.md").exists():
            return d
    return None


def project_files_version(root: Path) -> str | None:
    """Version stamped into .mendel/AGENTS.md by `mendel init` (None if unstamped, i.e. older than stamps)."""
    try:
        head = (root / ".mendel" / "AGENTS.md").read_text(encoding="utf-8")[:500]
    except OSError:
        return None
    m = STAMP.search(head)
    return m.group(1) if m else None


def messages(force: bool = False, release_only: bool = False) -> list[str]:
    """Notices to show. force: check the network now; otherwise use the cache only."""
    if disabled():
        return []
    out = []
    current = installed_version()
    latest = refresh() if force else read_cache().get("latest")
    if latest and newer(latest, current):
        out.append(
            f"mendel {latest} is available (installed: {current}). Upgrade with `{UPGRADE_CMD}`, "
            "then run `mendel init` in this project and in every other project that uses mendel, "
            "so each project's agent instructions match the new version."
        )
    root = find_project()
    if root and not release_only:
        stamped = project_files_version(root)
        if stamped is None or newer(current, stamped):
            out.append(
                f"This project's mendel agent instructions ({root / '.mendel' / 'AGENTS.md'}) are from "
                f"{'an older mendel' if stamped is None else 'mendel ' + stamped}; mendel {current} is installed. "
                f"Run `mendel init {root}` to update them."
            )
    return out


UPGRADE_HEADING = re.compile(r"^## v(\d+\.\d+\.\d+)\b.*$", re.M)


def upgrade_sections(text: str, after: str, upto: str) -> list[tuple[str, str]]:
    """(version, section text) from UPGRADING.md for versions in (after, upto], newest first."""
    heads = list(UPGRADE_HEADING.finditer(text))
    out = []
    for i, m in enumerate(heads):
        v = m.group(1)
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        if newer(v, after) and not newer(v, upto):
            out.append((v, text[m.start():end].strip()))
    return out


def record_upgrade(root: Path, previous: str, current: str) -> list[tuple[str, str]]:
    """After `mendel init` upgrades a project: remember there are notes for the agent to go through."""
    from importlib.resources import files

    text = files("mendel").joinpath("agent/UPGRADING.md").read_text(encoding="utf-8")
    notes = upgrade_sections(text, previous, current)
    if notes:
        f = root / ".mendel" / "upgrade-notes.json"
        old = pending_upgrade(root)
        start = old["from"] if old and newer(previous, old["from"]) else previous
        f.write_text(json.dumps({"from": start, "to": current, "versions": [v for v, _ in notes]}))
    return notes


def pending_upgrade(root: Path) -> dict | None:
    try:
        return json.loads((root / ".mendel" / "upgrade-notes.json").read_text())
    except Exception:
        return None


def ack_upgrade(root: Path) -> bool:
    f = root / ".mendel" / "upgrade-notes.json"
    if f.exists():
        f.unlink()
        return True
    return False


def notify_on_command() -> None:
    """Called before ordinary CLI commands: reads the cache only (no network), prints
    the release notice to stderr at most once a day, never raises."""
    try:
        cached = read_cache()
        if time.time() - cached.get("notified", 0) < CHECK_EVERY:
            return
        msgs = messages(release_only=True)
        for m in msgs:
            print(f"mendel: {m}", file=sys.stderr)
        if msgs:
            write_cache({**cached, "notified": time.time()})
    except Exception:
        pass
