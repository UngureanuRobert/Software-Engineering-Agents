"""Sandbox contract: run one typed command against a snapshot of a workspace, isolated and bounded.

A request carries the workspace as a tar archive (or a directory that is archived), never a path the command could
write back to. The backend copies it into a fresh environment, installs the repository's pinned requirements from the
local wheelhouse when they differ from the image's baseline, runs the command with resource limits and returns the
exit code, bounded output and the report files the caller asked for.
"""

from __future__ import annotations

import io
import tarfile
from abc import ABC, abstractmethod
from collections.abc import Iterable
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, Field

MAX_OUTPUT_BYTES = 200_000
REPORTS_DIR = ".engineering-agents-reports"
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", REPORTS_DIR, "node_modules"}


class Limits(BaseModel):
    cpus: float = 1.0
    memory_mb: int = 1024
    pids: int = 256
    timeout_s: int = 300


class SandboxRequest(BaseModel):
    """One command. ``argv`` is executed as a list (never through a shell) in the workspace root."""

    profile: str = Field(description="execution profile / image, normally the repository name, e.g. 'shopapi'")
    argv: list[str]
    archive: bytes = Field(repr=False, description="tar archive of the workspace")
    limits: Limits = Field(default_factory=Limits)
    network: bool = False
    env: dict[str, str] = Field(default_factory=dict)
    collect: list[str] = Field(default_factory=list, description="workspace-relative files to return")
    extra_files: dict[str, bytes] = Field(default_factory=dict, repr=False, description="files added before running")
    label: str = ""


class SandboxResult(BaseModel):
    exit_code: int
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool = False
    oom_killed: bool = False
    output_truncated: bool = False
    collected: dict[str, bytes] = Field(default_factory=dict, repr=False)
    backend: str = ""
    image: str = ""
    workdir: str = Field(default="", description="where the workspace was extracted (to relativize tool output)")

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and not self.oom_killed


class SandboxBackend(ABC):
    name = "abstract"

    @abstractmethod
    async def run(self, request: SandboxRequest) -> SandboxResult: ...

    async def close(self) -> None:  # pragma: no cover - default no-op
        return None


class SandboxUnavailable(RuntimeError):
    pass


def _skip(path: PurePosixPath) -> bool:
    return any(part in SKIP_DIRS for part in path.parts)


def archive_directory(directory: Path, extra: dict[str, bytes] | None = None) -> bytes:
    """Tar a workspace directory (deterministic order, no VCS or cache directories)."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for path in sorted(directory.rglob("*")):
            rel = PurePosixPath(path.relative_to(directory).as_posix())
            if _skip(rel) or path.is_symlink() or not path.is_file():
                continue
            info = tarfile.TarInfo(str(rel))
            data = path.read_bytes()
            info.size = len(data)
            info.mode = 0o644
            info.mtime = 0
            tar.addfile(info, io.BytesIO(data))
        for name, data in (extra or {}).items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


SANDBOX_UID = 1000
_EMPTY_TAR = bytes(1024)  # two zero blocks: a valid, empty tar archive


def _owned(info: tarfile.TarInfo, mode: int) -> tarfile.TarInfo:
    info.uid = info.gid = SANDBOX_UID
    info.uname = info.gname = "sandbox"
    info.mode = mode
    info.mtime = 0
    return info


def add_files(archive: bytes, files: dict[str, bytes]) -> bytes:
    """The archive as the sandbox receives it: ``files`` added (replacing same-named members), every entry owned by
    the sandbox user, explicit directory entries (so extraction never creates root-owned directories the command
    cannot write to, e.g. for ``__pycache__``), regular files and directories only, relative paths only."""
    buffer = io.BytesIO()
    directories: set[str] = set()

    def add_parents(dst: tarfile.TarFile, name: str) -> None:
        parts = PurePosixPath(name).parts[:-1]
        for i in range(1, len(parts) + 1):
            directory = "/".join(parts[:i])
            if directory not in directories:
                directories.add(directory)
                entry = _owned(tarfile.TarInfo(directory), 0o755)
                entry.type = tarfile.DIRTYPE
                dst.addfile(entry)

    def safe(name: str) -> str | None:
        path = PurePosixPath(name[2:] if name.startswith("./") else name)
        if path.is_absolute() or ".." in path.parts or not path.parts:
            return None
        return str(path)

    source = archive or _EMPTY_TAR
    with tarfile.open(fileobj=io.BytesIO(source), mode="r") as src, tarfile.open(fileobj=buffer, mode="w") as dst:
        for member in src.getmembers():
            name = safe(member.name)
            if name is None or name in files:
                continue
            if member.isdir():
                if name not in directories:
                    add_parents(dst, name + "/x")
                continue
            if not member.isfile():
                continue  # links and devices never reach a sandbox
            add_parents(dst, name)
            info = _owned(tarfile.TarInfo(name), 0o755 if member.mode & 0o111 else 0o644)
            info.size = member.size
            dst.addfile(info, src.extractfile(member))
        for raw, data in files.items():
            name = safe(raw)
            if name is None:
                raise ValueError(f"invalid file name for the sandbox: {raw!r}")
            add_parents(dst, name)
            info = _owned(tarfile.TarInfo(name), 0o644)
            info.size = len(data)
            dst.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def safe_extract(archive: bytes, dest: Path) -> None:
    """Extract only regular files with relative paths inside ``dest`` (no links, no absolute paths, no ``..``)."""
    dest = dest.resolve()
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r") as tar:
        for member in tar.getmembers():
            if not member.isfile() and not member.isdir():
                continue
            target = (dest / member.name).resolve()
            if not target.is_relative_to(dest):
                raise ValueError(f"archive member escapes the workspace: {member.name}")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            extracted = tar.extractfile(member)
            target.write_bytes(extracted.read() if extracted else b"")


def bound(text: bytes, limit: int = MAX_OUTPUT_BYTES) -> tuple[str, bool]:
    if len(text) <= limit:
        return text.decode("utf-8", "replace"), False
    head = text[: limit // 2].decode("utf-8", "replace")
    tail = text[-limit // 2 :].decode("utf-8", "replace")
    return f"{head}\n... [{len(text) - limit} bytes truncated] ...\n{tail}", True


def iter_collect(root: Path, names: Iterable[str]) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for name in names:
        path = (root / name).resolve()
        if path.is_relative_to(root.resolve()) and path.is_file():
            out[name] = path.read_bytes()
    return out
