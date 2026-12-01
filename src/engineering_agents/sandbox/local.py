"""Local subprocess backend — for unit tests and task authoring only.

It gives none of the isolation the Docker and Kubernetes backends give (no network block, no filesystem isolation
beyond a temporary copy), so it refuses to run unless explicitly allowed (``allow=True`` or
``ENGINEERING_AGENTS_ALLOW_LOCAL_SANDBOX=1``). Environments are virtualenvs keyed by the hash of the workspace's
``requirements.txt``, created with uv and filled from PyPI plus the local wheelhouse.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from engineering_agents.sandbox.base import (
    SandboxBackend,
    SandboxRequest,
    SandboxResult,
    SandboxUnavailable,
    add_files,
    bound,
    iter_collect,
    safe_extract,
)

TOOLS = ("ruff==0.17.5", "mypy==2.4.1")


def _root() -> Path:
    return Path(__file__).resolve().parents[3]


def ensure_local_wheels() -> Path:
    """Build the internal ledgerfmt wheels into targets/wheelhouse/dist if they are missing."""
    wheelhouse = _root() / "targets" / "wheelhouse"
    dist = wheelhouse / "dist"
    dist.mkdir(parents=True, exist_ok=True)
    for source in sorted(wheelhouse.glob("ledgerfmt-*")):
        version = source.name.split("-", 1)[1]
        if not list(dist.glob(f"ledgerfmt-{version}-*.whl")):
            subprocess.run(
                ["uv", "build", "--wheel", "--out-dir", str(dist), str(source)], check=True, capture_output=True
            )
    return dist


class LocalBackend(SandboxBackend):
    name = "local"

    def __init__(self, cache_dir: Path | None = None, *, allow: bool = False) -> None:
        if not (allow or os.environ.get("ENGINEERING_AGENTS_ALLOW_LOCAL_SANDBOX") == "1"):
            raise SandboxUnavailable(
                "the local sandbox runs code without isolation; "
                "pass allow=True or set ENGINEERING_AGENTS_ALLOW_LOCAL_SANDBOX=1"
            )
        self.cache_dir = cache_dir or _root() / ".agents" / "venvs"
        self._locks: dict[str, asyncio.Lock] = {}

    def _python(self, venv: Path) -> Path:
        return venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")

    def _environment(self, requirements: bytes) -> Path:
        key = hashlib.sha256(requirements.replace(b"\r\n", b"\n")).hexdigest()[:16]
        venv = self.cache_dir / key
        marker = venv / ".engineering-agents-ready"
        if marker.exists():
            return venv
        if venv.exists():
            shutil.rmtree(venv)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        dist = ensure_local_wheels()
        subprocess.run(["uv", "venv", "-q", "--python", "3.12", str(venv)], check=True, capture_output=True)
        req_file = venv / "requirements.txt"
        req_file.write_bytes(requirements)
        env = {**os.environ, "VIRTUAL_ENV": str(venv)}
        subprocess.run(
            ["uv", "pip", "install", "-q", "--find-links", str(dist), "-r", str(req_file), *TOOLS],
            check=True,
            capture_output=True,
            env=env,
        )
        marker.write_text(key)
        return venv

    async def run(self, request: SandboxRequest) -> SandboxResult:
        archive = add_files(request.archive, request.extra_files)
        workdir = Path(tempfile.mkdtemp(prefix="engineering-agents-local-"))
        try:
            safe_extract(archive, workdir)
            requirements = (
                (workdir / "requirements.txt").read_bytes() if (workdir / "requirements.txt").exists() else b""
            )
            lock = self._locks.setdefault(hashlib.sha256(requirements).hexdigest(), asyncio.Lock())
            async with lock:
                venv = await asyncio.to_thread(self._environment, requirements)
            argv = list(request.argv)
            if argv and argv[0] == "python":
                argv[0] = str(self._python(venv))
            env = {
                "PATH": os.pathsep.join([str(self._python(venv).parent), os.environ.get("PATH", "")]),
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONHASHSEED": "0",
                "HOME": str(workdir),
                "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
                "TEMP": str(workdir / ".tmp"),
                "TMP": str(workdir / ".tmp"),
                **request.env,
            }
            (workdir / ".tmp").mkdir(exist_ok=True)
            started = time.monotonic()
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(workdir),
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            timed_out = False
            try:
                out, err = await asyncio.wait_for(proc.communicate(), timeout=request.limits.timeout_s)
            except TimeoutError:
                timed_out = True
                proc.kill()
                out, err = await proc.communicate()
            duration = time.monotonic() - started
            stdout, t1 = bound(out)
            stderr, t2 = bound(err)
            return SandboxResult(
                exit_code=proc.returncode if proc.returncode is not None else -1,
                stdout=stdout,
                stderr=stderr,
                duration_s=round(duration, 3),
                timed_out=timed_out,
                output_truncated=t1 or t2,
                collected=iter_collect(workdir, request.collect),
                backend=self.name,
                image=f"venv:{venv.name}",
                workdir=str(workdir),
            )
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
