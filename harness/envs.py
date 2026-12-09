"""Conda environments that scenarios need, built on first use and cached.

`ensure("qc")` builds harness/envs/qc.yml into ~/.cache/mendel-harness/envs/qc-<hash>/ (or
$MENDEL_HARNESS_CACHE) and returns its folder. The hash is of the yml, so editing it builds a
fresh env; old ones can be deleted by hand. On Apple Silicon, if a package has no arm64 build,
it retries with Intel (osx-64) packages, which run under Rosetta.
"""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent / "envs"
DONE = ".mendel-harness-ready"


class EnvError(Exception):
    pass


def cache_root() -> Path:
    return Path(os.environ.get("MENDEL_HARNESS_CACHE") or Path.home() / ".cache" / "mendel-harness") / "envs"


def conda_exe() -> str | None:
    for name in ("mamba", "micromamba", "conda"):
        exe = shutil.which(name) or (os.environ.get("CONDA_EXE") if name == "conda" else None)
        if exe:
            return exe
    return None


def env_dir(name: str) -> Path:
    spec = (HERE / f"{name}.yml").read_bytes()
    return cache_root() / f"{name}-{hashlib.sha256(spec).hexdigest()[:10]}"


def ensure(name: str, quiet: bool = False) -> Path:
    """The env's folder (bin/ has the tools), building it if needed. Raises EnvError if it can't."""
    target = env_dir(name)
    if (target / DONE).exists():
        return target
    exe = conda_exe()
    if not exe:
        raise EnvError("no conda/mamba/micromamba on PATH to build the env")
    yml = HERE / f"{name}.yml"
    attempts = [{}]
    if platform.system() == "Darwin" and platform.machine() == "arm64":
        attempts.append({"CONDA_SUBDIR": "osx-64"})
    errors = []
    for extra in attempts:
        shutil.rmtree(target, ignore_errors=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        if not quiet:
            how = " with Intel packages (Rosetta)" if extra else ""
            print(f"  building conda env {name}{how} into {target} (first time only; a few minutes)", flush=True)
        cmd = [exe, "env", "create", "-y" if "micromamba" in exe else "--quiet", "-p", str(target), "-f", str(yml)]
        out = subprocess.run([c for c in cmd if c], capture_output=True, text=True,
                             env={**os.environ, **extra}, timeout=3600)
        if out.returncode == 0:
            if extra:  # keep the env Intel for later installs into it
                (target / ".condarc").write_text("subdir: osx-64\n")
            (target / DONE).write_text("ok\n")
            return target
        errors.append((out.stderr or out.stdout).strip()[-1500:])
    shutil.rmtree(target, ignore_errors=True)
    raise EnvError(f"couldn't build {name} env:\n" + "\n---\n".join(errors))
