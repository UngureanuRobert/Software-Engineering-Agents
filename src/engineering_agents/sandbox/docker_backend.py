"""Docker backend: one fresh, locked-down container per command.

The workspace is copied in as a tar archive (no bind mount of a host path, so it behaves the same on Linux, Docker
Desktop and inside Compose behind a socket proxy). The container runs as a non-root user with no network, no
capabilities, no privilege escalation, a read-only root filesystem, a tmpfs /tmp, and CPU / memory / process limits.
Report files are read back from the stopped container and the container is removed with its anonymous volume.
"""

from __future__ import annotations

import asyncio
import io
import tarfile
import time
from typing import Any

from engineering_agents.sandbox.base import (
    REPORTS_DIR,
    Limits,
    SandboxBackend,
    SandboxRequest,
    SandboxResult,
    SandboxUnavailable,
    add_files,
    bound,
)

WORKDIR = "/workspace"
MAX_FILE_BYTES = 512 * 1024 * 1024  # a runaway command must not fill the Docker disk


class DockerBackend(SandboxBackend):
    name = "docker"
    limits: Limits | None = None

    def __init__(
        self,
        *,
        image_prefix: str = "engineering-agents-sandbox",
        concurrency: int = 3,
        read_only_root: bool = True,
        base_url: str | None = None,
        limits: Limits | None = None,
    ) -> None:
        try:
            import docker
        except ImportError as exc:  # pragma: no cover
            raise SandboxUnavailable("the docker package is not installed") from exc
        try:
            self.client = docker.DockerClient(base_url=base_url) if base_url else docker.from_env()
            self.client.ping()
        except Exception as exc:
            raise SandboxUnavailable(f"cannot reach the Docker engine: {exc}") from exc
        self.image_prefix = image_prefix
        self.read_only_root = read_only_root
        self.limits = limits
        self._slots = asyncio.Semaphore(concurrency)

    def image_for(self, profile: str) -> str:
        return f"{self.image_prefix}-{profile}:latest"

    async def run(self, request: SandboxRequest) -> SandboxResult:
        async with self._slots:
            return await asyncio.to_thread(self._run, request)

    def _run(self, request: SandboxRequest) -> SandboxResult:
        from docker.types import LogConfig, Mount, Ulimit

        image = self.image_for(request.profile)
        limits = request.limits
        if self.limits is not None:  # CPU, memory and processes are the deployment's; the timeout is the command's
            limits = self.limits.model_copy(update={"timeout_s": request.limits.timeout_s})
        env = {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0", "HOME": "/tmp", **request.env}
        kwargs: dict[str, Any] = {
            "image": image,
            "command": request.argv,
            "working_dir": WORKDIR,
            "user": "1000:1000",
            "environment": env,
            "network_mode": "bridge" if request.network else "none",
            "mem_limit": f"{limits.memory_mb}m",
            "memswap_limit": f"{limits.memory_mb}m",
            "nano_cpus": int(limits.cpus * 1_000_000_000),
            "pids_limit": limits.pids,
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges:true"],
            "read_only": self.read_only_root,
            "tmpfs": {"/tmp": "rw,size=512m,mode=1777"},
            "mounts": [Mount(target=WORKDIR, source=None, type="volume")],
            "labels": {"engineering_agents.sandbox": "1", "engineering_agents.label": request.label[:60]},
            # code that prints or writes in a loop must not fill the host: keep the last megabytes of output
            "log_config": LogConfig(type=LogConfig.types.JSON, config={"max-size": "8m", "max-file": "1"}),
            "ulimits": [Ulimit(name="fsize", soft=MAX_FILE_BYTES, hard=MAX_FILE_BYTES)],
            "detach": True,
        }
        try:
            container = self.client.containers.create(**kwargs)
        except Exception as exc:
            raise SandboxUnavailable(f"cannot create a sandbox container from {image}: {exc}") from exc
        started = time.monotonic()
        timed_out = False
        try:
            archive = add_files(request.archive, request.extra_files)
            if not container.put_archive(WORKDIR, archive):
                raise SandboxUnavailable("could not copy the workspace into the sandbox")
            container.start()
            try:
                status = container.wait(timeout=limits.timeout_s)
                exit_code = int(status.get("StatusCode", -1))
            except Exception:  # noqa: BLE001 - requests timeout while waiting
                timed_out = True
                container.kill()
                exit_code = -9
            duration = time.monotonic() - started
            container.reload()
            oom = bool(container.attrs.get("State", {}).get("OOMKilled"))
            stdout, t1 = bound(container.logs(stdout=True, stderr=False) or b"")
            stderr, t2 = bound(container.logs(stdout=False, stderr=True) or b"")
            collected = self._collect(container, request.collect)
            return SandboxResult(
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                duration_s=round(duration, 3),
                timed_out=timed_out,
                oom_killed=oom,
                output_truncated=t1 or t2,
                collected=collected,
                backend=self.name,
                image=image,
                workdir=WORKDIR,
            )
        finally:
            try:
                container.remove(force=True, v=True)
            except Exception:  # noqa: BLE001, S110 - best effort cleanup
                pass

    def _collect(self, container: Any, names: list[str]) -> dict[str, bytes]:
        wanted = [n for n in names if n.startswith(REPORTS_DIR + "/") or "/" not in n]
        out: dict[str, bytes] = {}
        for name in wanted:
            try:
                stream, _stat = container.get_archive(f"{WORKDIR}/{name}")
            except Exception:  # noqa: BLE001, S112 - the file was not produced
                continue
            data = b"".join(stream)
            with tarfile.open(fileobj=io.BytesIO(data), mode="r") as tar:
                for member in tar.getmembers():
                    if member.isfile():
                        extracted = tar.extractfile(member)
                        if extracted is not None:
                            out[name] = extracted.read(5_000_000)
                        break
        return out
