"""A thin, typed wrapper around the git CLI.

Every commit Software Engineering Agents creates goes through :func:`deterministic_env`, so the same tree, message and parents always give the
same commit SHA (benchmark base commits are reproducible across machines).
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

FIXED_DATE = "2026-01-01T00:00:00+00:00"


class GitError(RuntimeError):
    def __init__(self, args: Sequence[str], returncode: int, stderr: str) -> None:
        super().__init__(f"git {' '.join(args)} failed ({returncode}): {stderr.strip()[:2000]}")
        self.args_ = list(args)
        self.returncode = returncode
        self.stderr = stderr


def deterministic_env(author: str = "engineering-agents", email: str = "engineering-agents@localhost", date: str = FIXED_DATE) -> dict[str, str]:
    return {
        "GIT_AUTHOR_NAME": author,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_AUTHOR_DATE": date,
        "GIT_COMMITTER_NAME": author,
        "GIT_COMMITTER_EMAIL": email,
        "GIT_COMMITTER_DATE": date,
    }


BASE_CONFIG = (
    "-c",
    "core.autocrlf=false",
    "-c",
    "core.fileMode=false",
    "-c",
    "core.safecrlf=false",
    "-c",
    "init.defaultBranch=main",
    "-c",
    "commit.gpgsign=false",
    "-c",
    "core.longpaths=true",
    "-c",
    "core.quotepath=false",
)


@dataclass(frozen=True)
class Git:
    """Run git against a repository (``git_dir``) and optionally a work tree."""

    git_dir: Path | None = None
    work_tree: Path | None = None
    cwd: Path | None = None

    def _base(self) -> list[str]:
        cmd = ["git", *BASE_CONFIG]
        if self.git_dir is not None:
            cmd += ["--git-dir", str(self.git_dir)]
        if self.work_tree is not None:
            cmd += ["--work-tree", str(self.work_tree)]
        return cmd

    def run(
        self,
        *args: str,
        input: bytes | str | None = None,
        env: Mapping[str, str] | None = None,
        check: bool = True,
        timeout: float = 120,
    ) -> str:
        return self.run_bytes(*args, input=input, env=env, check=check, timeout=timeout).decode("utf-8", "replace")

    def run_bytes(
        self,
        *args: str,
        input: bytes | str | None = None,
        env: Mapping[str, str] | None = None,
        check: bool = True,
        timeout: float = 120,
    ) -> bytes:
        full_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
        full_env.pop("GIT_DIR", None)
        full_env.pop("GIT_WORK_TREE", None)
        if env:
            full_env.update(env)
        data = input.encode() if isinstance(input, str) else input
        proc = subprocess.run(
            [*self._base(), *args],
            input=data,
            capture_output=True,
            env=full_env,
            cwd=str(self.cwd or self.work_tree or self.git_dir or Path.cwd()),
            timeout=timeout,
            check=False,
        )
        if check and proc.returncode != 0:
            raise GitError(args, proc.returncode, proc.stderr.decode("utf-8", "replace"))
        return proc.stdout


def init_bare(path: Path) -> Git:
    path.mkdir(parents=True, exist_ok=True)
    git = Git(git_dir=path)
    if not (path / "HEAD").exists():
        git.run("init", "--bare", "--quiet")
    return git


def snapshot_directory(
    git_dir: Path,
    directory: Path,
    message: str,
    *,
    parents: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    """Commit the full content of ``directory`` into ``git_dir`` (no ref is moved). Returns (commit, tree)."""
    index = git_dir / f"engineering-agents-index-{os.getpid()}"
    try:
        git = Git(git_dir=git_dir, work_tree=directory)
        index_env = {"GIT_INDEX_FILE": str(index)}
        git.run("add", "--all", "--force", ".", env=index_env)
        tree = git.run("write-tree", env=index_env).strip()
        parent_args: list[str] = []
        for parent in parents:
            parent_args += ["-p", parent]
        commit = Git(git_dir=git_dir).run(
            "commit-tree", tree, *parent_args, "-m", message, env={**deterministic_env(), **(env or {})}
        )
        return commit.strip(), tree
    finally:
        index.unlink(missing_ok=True)


def apply_patch(directory: Path, patch: Path | bytes, *, reverse: bool = False, check_only: bool = False) -> None:
    """Apply a unified diff to a plain directory (no repository needed)."""
    args = ["apply", "--whitespace=nowarn", "--recount"]
    if reverse:
        args.append("--reverse")
    if check_only:
        args.append("--check")
    data = patch.read_bytes() if isinstance(patch, Path) else patch
    # never let git discover an enclosing repository: paths must be relative to ``directory``
    env = {"GIT_CEILING_DIRECTORIES": str(directory.resolve().parent)}
    Git(cwd=directory).run(*args, "-", input=data, env=env)


def remove_tree(path: Path) -> None:
    """shutil.rmtree that also removes read-only files (git objects on Windows)."""

    def retry(func, target, _exc):
        os.chmod(target, stat.S_IWRITE)
        func(target)

    if path.exists():
        shutil.rmtree(path, onexc=retry)
