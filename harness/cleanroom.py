"""A clean room: a throwaway project with a fresh install of Mendel, as a new user would have it.

Layout (outside the repo, so the agent can't see this repo's CLAUDE.md or .venv):

    <tmp>/mendel-cleanroom-XXXX/
        tools/        uv tool dir; tools/bin/mendel is the only mendel on PATH
        project/      the researcher's project (agent cwd, `mendel init` + `mendel serve` here)
        serve.log
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def clean_env(tool_bin: Path) -> dict[str, str]:
    """The caller's environment minus anything that would leak the dev checkout into the room."""
    env = dict(os.environ)
    for k in ("VIRTUAL_ENV", "MENDEL_URL", "PYTHONPATH", "UV_PROJECT_ENVIRONMENT", "CLAUDECODE",
              "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT"):
        env.pop(k, None)
    venv_bins = {str(REPO / ".venv" / "bin"), str(REPO / ".venv" / "Scripts")}
    path = [p for p in env.get("PATH", "").split(os.pathsep) if p and p not in venv_bins]
    env["PATH"] = os.pathsep.join([str(tool_bin), *path])
    env["UV_TOOL_DIR"] = str(tool_bin.parent)
    env["UV_TOOL_BIN_DIR"] = str(tool_bin)
    env["PYTHONUNBUFFERED"] = "1"
    return env


@dataclass
class CleanRoom:
    base: Path
    project: Path
    tool_bin: Path
    env: dict[str, str]
    source: str
    url: str = ""
    log: list[dict] = field(default_factory=list)  # setup commands and their output, for the report
    _server: subprocess.Popen | None = None

    @classmethod
    def create(cls, source: str | None = None) -> "CleanRoom":
        base = Path(tempfile.mkdtemp(prefix="mendel-cleanroom-"))
        tool_bin = base / "tools" / "bin"
        tool_bin.mkdir(parents=True)
        (base / "project").mkdir()
        return cls(base=base, project=base / "project", tool_bin=tool_bin,
                   env=clean_env(tool_bin), source=source or str(REPO))

    def prepend_path(self, dirs: list[str | Path]) -> None:
        """Put tools on PATH for the agent and the kernels (call before serve), like an activated env."""
        if dirs:
            self.env["PATH"] = os.pathsep.join([str(self.tool_bin), *map(str, dirs),
                                                 *self.env["PATH"].split(os.pathsep)[1:]])
            self.log.append({"cmd": "PATH += " + os.pathsep.join(map(str, dirs)), "rc": None, "out": "", "secs": 0})

    # ---------- setup ----------
    def sh(self, *cmd: str, cwd: Path | None = None, check: bool = True, timeout: float = 600) -> str:
        t0 = time.time()
        p = subprocess.run(list(cmd), cwd=cwd or self.project, env=self.env, capture_output=True,
                           text=True, timeout=timeout)
        out = (p.stdout + p.stderr).strip()
        self.log.append({"cmd": " ".join(cmd), "rc": p.returncode, "out": out, "secs": round(time.time() - t0, 1)})
        if check and p.returncode:
            raise RuntimeError(f"clean room setup failed: {' '.join(cmd)}\n{out}")
        return out

    def install(self) -> None:
        """Fresh `uv tool install` of Mendel (local checkout by default, or a git URL)."""
        self.sh("uv", "tool", "install", "--reinstall-package", "mendel-agent", self.source, cwd=self.base)
        mendel = shutil.which("mendel", path=self.env["PATH"])
        if not mendel or Path(mendel).parent != self.tool_bin:
            raise RuntimeError(f"`mendel` on the clean room PATH is {mendel}, not the fresh install in {self.tool_bin}")

    def seed(self, files: dict[str, str | bytes | Path] | None) -> None:
        """Put the researcher's starting files in the project. Values: text, bytes, or a Path to copy."""
        for rel, content in (files or {}).items():
            dest = self.project / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, Path):
                (shutil.copytree if content.is_dir() else shutil.copy2)(content, dest)
            elif isinstance(content, bytes):
                dest.write_bytes(content)
            else:
                dest.write_text(content, encoding="utf-8")

    def init(self) -> None:
        self.sh(str(self.tool_bin / "mendel"), "init", ".")

    def serve(self) -> str:
        port = free_port()
        self.url = f"http://127.0.0.1:{port}"
        logf = open(self.base / "serve.log", "w")
        self._server = subprocess.Popen([str(self.tool_bin / "mendel"), "serve", ".", "--port", str(port), "--no-browser"],
                                        cwd=self.project, env=self.env, stdout=logf, stderr=subprocess.STDOUT)
        for _ in range(200):
            if self._server.poll() is not None:
                raise RuntimeError("mendel serve exited:\n" + (self.base / "serve.log").read_text())
            try:
                urllib.request.urlopen(self.url + "/api/notebooks", timeout=1).read()
                break
            except Exception:
                time.sleep(0.1)
        else:
            raise RuntimeError("mendel serve did not come up:\n" + (self.base / "serve.log").read_text())
        self.log.append({"cmd": f"mendel serve . --port {port} --no-browser", "rc": None, "out": f"up at {self.url}", "secs": 0})
        return self.url

    def version(self) -> str:
        try:
            out = subprocess.run(["git", "-C", str(REPO), "describe", "--always", "--dirty"],
                                 capture_output=True, text=True).stdout.strip()
        except OSError:
            out = ""
        return f"{self.source} @ {out}" if self.source == str(REPO) and out else self.source

    # ---------- teardown ----------
    def stop(self) -> None:
        if self._server and self._server.poll() is None:
            self._server.terminate()
            try:
                self._server.wait(10)
            except subprocess.TimeoutExpired:
                self._server.kill()

    def collect(self, dest: Path) -> None:
        """Copy what the run produced (project files, server log) into the run folder."""
        ignore = shutil.ignore_patterns(".ipynb_checkpoints", "__pycache__")
        shutil.copytree(self.project, dest / "project", ignore=ignore, dirs_exist_ok=True)
        if (self.base / "serve.log").exists():
            shutil.copy2(self.base / "serve.log", dest / "serve.log")

    def destroy(self) -> None:
        self.stop()
        shutil.rmtree(self.base, ignore_errors=True)

    def api(self, method: str, route: str, body: dict | None = None):
        req = urllib.request.Request(self.url + route, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read() or b"null")
