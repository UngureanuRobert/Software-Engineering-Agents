"""The Docker sandbox really isolates: no network, no root, no capabilities, read-only image, bounded memory, processes,
time and output, no Docker socket, no host environment, and nothing left behind. Needs Docker and the sandbox image
(engineering-agents sandbox build)."""

from __future__ import annotations

import io
import json
import os
import tarfile

import pytest

from engineering_agents.sandbox.base import Limits, SandboxRequest, SandboxUnavailable

pytestmark = pytest.mark.docker

PROFILE = "ledgerlib"


@pytest.fixture(scope="module")
def backend():  # type: ignore[no-untyped-def]
    try:
        from engineering_agents.sandbox.docker_backend import DockerBackend

        docker_backend = DockerBackend(concurrency=4)
        docker_backend.client.images.get(docker_backend.image_for(PROFILE))
    except (SandboxUnavailable, Exception) as exc:  # noqa: BLE001 - no engine or no image: skip, do not fail
        pytest.skip(f"Docker sandbox not available: {exc}")
    return docker_backend


def _archive(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


async def _python(backend, code: str, *, limits: Limits | None = None, env: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
    request = SandboxRequest(
        profile=PROFILE,
        argv=["python", "-c", code],
        archive=_archive({"hello.txt": "hi\n"}),
        limits=limits or Limits(timeout_s=60),
        env=env or {},
        label="isolation-test",
    )
    return await backend.run(request)


PROBE = r"""
import json, os, socket
out = {"uid": os.getuid(), "gid": os.getgid()}
status = dict(line.split(":", 1) for line in open("/proc/self/status") if ":" in line)
out["cap_eff"] = status["CapEff"].strip()
out["no_new_privs"] = status["NoNewPrivs"].strip()
def can_write(path):
    try:
        with open(path, "w") as fh:
            fh.write("x")
        return True
    except OSError:
        return False
out["write_usr"] = can_write("/usr/lib/engineering-agents-probe")
out["write_venv"] = can_write("/opt/venv/engineering-agents-probe")
out["write_wheelhouse"] = can_write("/wheelhouse/engineering-agents-probe.whl")
out["write_workspace"] = can_write("/workspace/new.txt")
out["write_tmp"] = can_write("/tmp/new.txt")
out["workspace_file"] = open("/workspace/hello.txt").read()
out["docker_socket"] = os.path.exists("/var/run/docker.sock")
try:
    socket.create_connection(("1.1.1.1", 53), timeout=3)
    out["tcp"] = True
except OSError:
    out["tcp"] = False
try:
    socket.getaddrinfo("pypi.org", 443)
    out["dns"] = True
except OSError:
    out["dns"] = False
out["env_keys"] = sorted(os.environ)
print(json.dumps(out))
"""


async def test_privileges_filesystem_network_and_environment(backend) -> None:  # type: ignore[no-untyped-def]
    os.environ["ENGINEERING_AGENTS_HOST_SECRET_FOR_TEST"] = "must-not-leak"
    result = await _python(backend, PROBE, env={"EXTRA": "1"})
    assert result.ok, result.stderr
    out = json.loads(result.stdout.strip().splitlines()[-1])
    assert (out["uid"], out["gid"]) == (1000, 1000)
    assert out["cap_eff"] == "0000000000000000"
    assert out["no_new_privs"] == "1"
    assert not out["write_usr"] and not out["write_venv"] and not out["write_wheelhouse"]
    assert out["write_workspace"] and out["write_tmp"]
    assert out["workspace_file"] == "hi\n"
    assert not out["docker_socket"]
    assert not out["tcp"] and not out["dns"]
    assert "ENGINEERING_AGENTS_HOST_SECRET_FOR_TEST" not in out["env_keys"] and "EXTRA" in out["env_keys"]


async def test_timeout_kills_the_command(backend) -> None:  # type: ignore[no-untyped-def]
    result = await _python(backend, "import time; time.sleep(60)", limits=Limits(timeout_s=3))
    assert result.timed_out and not result.ok
    assert result.duration_s < 20


async def test_memory_limit(backend) -> None:  # type: ignore[no-untyped-def]
    code = "blocks = []\nfor _ in range(64):\n    blocks.append(bytearray(16 * 1024 * 1024))\nprint('survived')"
    result = await _python(backend, code, limits=Limits(memory_mb=192, timeout_s=60))
    assert not result.ok and "survived" not in result.stdout
    assert result.oom_killed or result.exit_code in (137, -9) or "MemoryError" in result.stderr


async def test_process_limit(backend) -> None:  # type: ignore[no-untyped-def]
    code = (
        "import subprocess, sys\n"
        "procs = []\n"
        "try:\n"
        "    for _ in range(80):\n"
        "        procs.append(subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)']))\n"
        "    print('spawned', len(procs))\n"
        "except (OSError, BlockingIOError) as exc:\n"
        "    print('limited after', len(procs), type(exc).__name__)\n"
        "finally:\n"
        "    for p in procs:\n"
        "        p.kill()\n"
    )
    result = await _python(backend, code, limits=Limits(pids=24, timeout_s=60))
    assert "limited after" in result.stdout, result.stdout + result.stderr


async def test_output_is_bounded(backend) -> None:  # type: ignore[no-untyped-def]
    result = await _python(backend, "print('x' * 1_000_000)")
    assert result.ok and result.output_truncated
    assert len(result.stdout) < 400_000


async def test_containers_are_removed(backend) -> None:  # type: ignore[no-untyped-def]
    await _python(backend, "print('bye')")
    left = backend.client.containers.list(all=True, filters={"label": "engineering_agents.label=isolation-test"})
    assert left == []


async def test_workspace_subdirectories_belong_to_the_sandbox_user(backend) -> None:  # type: ignore[no-untyped-def]
    # Regression: implicit (root-owned) directories made `compileall` fail with "Permission denied: __pycache__"
    # inside Linux containers; Windows hosts had hidden it.
    request = SandboxRequest(
        profile=PROFILE,
        argv=[
            "python",
            "-c",
            "import compileall, os, sys; ok = compileall.compile_dir('pkg', quiet=1); "
            "open('pkg/sub/out.txt', 'w').write('x'); print(ok, os.stat('pkg').st_uid)",
        ],
        archive=_archive({"pkg/sub/mod.py": "X = 1\n", "pkg/__init__.py": ""}),
        limits=Limits(timeout_s=60),
        extra_files={"pkg/sub/extra.py": b"Y = 2\n"},
        label="isolation-test",
    )
    result = await backend.run(request)
    assert result.ok, result.stderr
    assert result.stdout.split() == ["True", "1000"]


async def test_runaway_output_does_not_fill_the_host(backend) -> None:  # type: ignore[no-untyped-def]
    code = "import sys\nfor _ in range(60_000):\n    sys.stdout.write('x' * 1000 + chr(10))\nprint('END')"
    result = await _python(backend, code)
    assert result.exit_code == 0 and result.output_truncated
    assert "END" in result.stdout and len(result.stdout) < 250_000  # the end of the output is what is kept


async def test_a_single_file_cannot_fill_the_disk(backend) -> None:  # type: ignore[no-untyped-def]
    code = (
        "f = open('/workspace/big', 'wb')\nf.seek(600 * 1024 * 1024)\n"
        "try:\n    f.write(b'x'); f.flush()\nexcept OSError as exc:\n    print('refused', exc.errno)"
    )
    result = await _python(backend, code)
    assert "refused 27" in result.stdout  # EFBIG


async def test_configured_limits_reach_the_container() -> None:
    from engineering_agents.sandbox.docker_backend import DockerBackend

    try:
        limited = DockerBackend(concurrency=1, limits=Limits(cpus=0.5, memory_mb=300, pids=64))
    except SandboxUnavailable as exc:
        pytest.skip(f"Docker sandbox not available: {exc}")
    code = "print(open('/sys/fs/cgroup/memory.max').read().strip(), open('/sys/fs/cgroup/pids.max').read().strip())"
    result = await _python(limited, code, limits=Limits(timeout_s=30))
    assert result.stdout.split() == [str(300 * 1024 * 1024), "64"], result.stdout + result.stderr
