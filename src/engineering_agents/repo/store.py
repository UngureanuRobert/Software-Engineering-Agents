"""Repository store and content-addressed workspaces.

The store is a directory of bare repositories that every worker can reach (a shared volume in Compose; see
``RemoteRepoStore`` for workers that only reach a git daemon). Workers never own state: a workspace is a plain directory
materialised from a commit with a private index, and every edit is turned back into a commit (a *checkpoint*) written
straight into the store. Checkpoint commits use a fixed date, so the same edit on the same parent produces the same
commit SHA — a retried activity finds the work it already did.
"""

from __future__ import annotations

import asyncio
import io
import os
import re
import tarfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from engineering_agents.repo.gitutil import Git, GitError, deterministic_env, init_bare, remove_tree, snapshot_directory

SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")
SHA = re.compile(r"^[0-9a-f]{40}$")


class StoreError(RuntimeError):
    pass


@dataclass(frozen=True)
class FileChange:
    status: str  # A, M, D, R
    path: str
    old_path: str = ""


@dataclass(frozen=True)
class MergeResult:
    ok: bool
    tree: str = ""
    conflicts: tuple[str, ...] = ()


class RepoStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)

    # -- repositories ---------------------------------------------------------------------------------------------

    def git_dir(self, repo: str) -> Path:
        if not SAFE_NAME.match(repo):
            raise StoreError(f"invalid repository name {repo!r}")
        return self.root / f"{repo}.git"

    def git(self, repo: str) -> Git:
        path = self.git_dir(repo)
        if not (path / "HEAD").exists():
            raise StoreError(f"unknown repository {repo!r}")
        return Git(git_dir=path)

    def exists(self, repo: str) -> bool:
        return (self.git_dir(repo) / "HEAD").exists()

    def register(self, repo: str, source: str) -> str:
        """Import a repository as a bare mirror and return its default branch head. ``source`` is a git URL, a local
        repository, or a plain directory (imported as one root commit on ``main``)."""
        path = self.git_dir(repo)
        if path.exists():
            raise StoreError(f"repository {repo!r} already exists")
        local = Path(source)
        if local.is_dir() and not (local / ".git").exists() and not (local / "HEAD").is_file():
            return self._import_directory(repo, local)
        Git(cwd=self.root).run("clone", "--bare", "--quiet", "--", source, str(path), timeout=600)
        return self.resolve(repo, "HEAD")

    def _import_directory(self, repo: str, directory: Path) -> str:
        import shutil
        import tempfile

        ignored = shutil.ignore_patterns(
            ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "*.pyc", ".venv", "node_modules"
        )
        path = self.git_dir(repo)
        with tempfile.TemporaryDirectory(prefix="engineering-agents-import-") as scratch:
            tree_dir = Path(scratch) / repo
            shutil.copytree(directory, tree_dir, ignore=ignored)
            git = init_bare(path)
            commit, _tree = snapshot_directory(path, tree_dir, f"Import {directory.name}")
            git.run("update-ref", "refs/heads/main", commit)
            git.run("symbolic-ref", "HEAD", "refs/heads/main")
            remove_tree(tree_dir)
        return commit

    def names(self) -> list[str]:
        return sorted(p.name.removesuffix(".git") for p in self.root.glob("*.git") if (p / "HEAD").exists())

    def init(self, repo: str) -> Git:
        return init_bare(self.git_dir(repo))

    def resolve(self, repo: str, ref: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9._/\-^~]{1,200}", ref):
            raise StoreError(f"invalid revision {ref!r}")
        try:
            return self.git(repo).run("rev-parse", "--verify", f"{ref}^{{commit}}").strip()
        except GitError as exc:
            raise StoreError(f"unknown revision {ref!r} in {repo}") from exc

    def has_commit(self, repo: str, sha: str) -> bool:
        if not SHA.match(sha):
            return False
        result = self.git(repo).run("cat-file", "-t", sha, check=False).strip()
        return result == "commit"

    def tree_of(self, repo: str, commit: str) -> str:
        return self.git(repo).run("rev-parse", f"{commit}^{{tree}}").strip()

    def update_ref(self, repo: str, ref: str, new: str, old: str | None = None) -> None:
        args = ["update-ref", ref, new]
        if old is not None:
            args.append(old)
        self.git(repo).run(*args)

    def delete_refs(self, repo: str, prefix: str) -> None:
        refs = self.git(repo).run("for-each-ref", "--format=%(refname)", prefix).split()
        for ref in refs:
            self.git(repo).run("update-ref", "-d", ref)

    # -- reading ----------------------------------------------------------------------------------------------------

    def list_files(self, repo: str, commit: str) -> list[str]:
        out = self.git(repo).run("ls-tree", "-r", "--name-only", "-z", commit)
        return [p for p in out.split("\0") if p]

    def read_file(self, repo: str, commit: str, path: str) -> bytes | None:
        try:
            return self.git(repo).run_bytes("show", f"{commit}:{path}")
        except GitError:
            return None

    def archive(self, repo: str, commit: str) -> bytes:
        return self.git(repo).run_bytes("archive", "--format=tar", commit, timeout=300)

    def changed_files(self, repo: str, base: str, head: str) -> list[FileChange]:
        out = self.git(repo).run("diff", "--name-status", "-z", "-M", base, head)
        parts = [p for p in out.split("\0") if p]
        changes: list[FileChange] = []
        i = 0
        while i < len(parts):
            status = parts[i]
            if status.startswith("R"):
                changes.append(FileChange("R", parts[i + 2], parts[i + 1]))
                i += 3
            else:
                changes.append(FileChange(status[0], parts[i + 1]))
                i += 2
        return changes

    def diff(self, repo: str, base: str, head: str, paths: list[str] | None = None, context: int = 3) -> str:
        args = ["diff", "--no-color", f"-U{context}", base, head]
        if paths:
            args += ["--", *paths]
        return self.git(repo).run(*args)

    def numstat(self, repo: str, base: str, head: str) -> tuple[int, int]:
        added = deleted = 0
        for line in self.git(repo).run("diff", "--numstat", base, head).splitlines():
            a, d, _ = line.split("\t", 2)
            added += int(a) if a.isdigit() else 0
            deleted += int(d) if d.isdigit() else 0
        return added, deleted

    def log(self, repo: str, commit: str, limit: int = 20) -> str:
        return self.git(repo).run("log", f"-n{limit}", "--format=%h %an %s", commit)

    # -- writing ----------------------------------------------------------------------------------------------------

    def commit_tree(
        self,
        repo: str,
        tree: str,
        parents: list[str],
        message: str,
        *,
        author: str = "engineering-agents",
        email: str = "",
    ) -> str:
        args = ["commit-tree", tree]
        for parent in parents:
            args += ["-p", parent]
        args += ["-m", message]
        env = deterministic_env(author=author, email=email or f"{author}@engineering_agents.local")
        return self.git(repo).run(*args, env=env).strip()

    def merge(self, repo: str, base: str, ours: str, theirs: str) -> MergeResult:
        """Three-way merge of two checkpoints without a work tree (git merge-tree --write-tree)."""
        git = self.git(repo)
        out = git.run("merge-tree", "--write-tree", "--merge-base", base, ours, theirs, check=False)
        lines = out.splitlines()
        if not lines:
            return MergeResult(False, conflicts=("merge-tree produced no output",))
        tree = lines[0].strip()
        conflicts = tuple(sorted({line.split("\t")[-1] for line in lines[1:] if "\t" in line}))
        if conflicts:
            return MergeResult(False, tree=tree, conflicts=conflicts)
        return MergeResult(True, tree=tree)


class Workspace:
    """A working directory for one lane of one task, materialised from checkpoints of the store."""

    def __init__(self, store: RepoStore, repo: str, path: Path) -> None:
        self.store = store
        self.repo = repo
        self.path = path
        self.index = path.parent / f".{path.name}.index"
        self.marker = path.parent / f".{path.name}.commit"
        self.lock = asyncio.Lock()

    def _git(self) -> Git:
        return Git(git_dir=self.store.git_dir(self.repo), work_tree=self.path)

    @property
    def env(self) -> dict[str, str]:
        return {"GIT_INDEX_FILE": str(self.index)}

    @property
    def commit(self) -> str:
        return self.marker.read_text().strip() if self.marker.exists() else ""

    def sync(self, commit: str) -> None:
        """Make the directory exactly the tree of ``commit`` (tracked files restored, untracked files removed)."""
        if self.commit == commit and self.path.exists() and not self.dirty():
            return
        self.path.mkdir(parents=True, exist_ok=True)
        git = self._git()
        git.run("read-tree", "--reset", "-u", commit, env=self.env)
        git.run("clean", "-fdxq", env=self.env)
        self.marker.write_text(commit)

    def dirty(self) -> bool:
        if not self.index.exists():
            return True
        out = self._git().run("status", "--porcelain", "--untracked-files=all", env=self.env)
        return bool(out.strip())

    def checkpoint(self, parent: str, message: str, *, author: str) -> str:
        """Commit the directory as a child of ``parent``; returns ``parent`` when nothing changed."""
        git = self._git()
        git.run("add", "--all", ".", env=self.env)
        tree = git.run("write-tree", env=self.env).strip()
        if tree == self.store.tree_of(self.repo, parent):
            self.marker.write_text(parent)
            return parent
        commit = self.store.commit_tree(self.repo, tree, [parent], message, author=author)
        self.marker.write_text(commit)
        return commit

    def resolve_path(self, relative: str, *, for_write: bool = False) -> Path:
        """A workspace-relative path, refusing anything that escapes the workspace or touches .git."""
        cleaned = relative.strip().replace("\\", "/")
        pure = PurePosixPath(cleaned)
        if not cleaned or pure.is_absolute() or ":" in cleaned or any(p in ("..", "") for p in pure.parts):
            if cleaned not in (".", "./"):
                raise StoreError(f"path {relative!r} is not a relative path inside the workspace")
        if pure.parts and pure.parts[0] in (".git",):
            raise StoreError("the .git directory is not accessible")
        target = (self.path / pure).resolve()
        root = self.path.resolve()
        if target != root and not target.is_relative_to(root):
            raise StoreError(f"path {relative!r} escapes the workspace")
        if for_write:
            # refuse writing through a symlink anywhere on the path, checked on the path as written: the resolved
            # target no longer contains the link
            probe = self.path
            for part in pure.parts:
                probe = probe / part
                if probe.is_symlink():
                    raise StoreError(f"path {relative!r} goes through a symbolic link")
        return target

    def changes(self) -> list[tuple[str, str]]:
        """(git status code, path) of every difference between the directory and its checkpoint; a rename is
        reported as a delete and an add."""
        out = self._git().run("status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames", env=self.env)
        return [(entry[:2], entry[3:]) for entry in out.split("\0") if entry]

    def archive(self, extra: dict[str, bytes] | None = None) -> bytes:
        from engineering_agents.sandbox.base import archive_directory

        return archive_directory(self.path, extra)


class WorkspaceManager:
    def __init__(self, store: RepoStore, root: Path) -> None:
        self.store = store
        self.root = root
        self._workspaces: dict[tuple[str, str], Workspace] = {}

    def get(self, task_id: str, repo: str, lane: str = "main") -> Workspace:
        key = (task_id, lane)
        if key not in self._workspaces:
            safe_lane = re.sub(r"[^A-Za-z0-9_.-]", "_", lane)
            path = self.root / task_id / safe_lane
            path.parent.mkdir(parents=True, exist_ok=True)
            self._workspaces[key] = Workspace(self.store, repo, path)
        return self._workspaces[key]

    def cleanup(self, task_id: str) -> None:
        for key in [k for k in self._workspaces if k[0] == task_id]:
            del self._workspaces[key]
        remove_tree(self.root / task_id)


def tar_members(archive: bytes) -> list[str]:
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r") as tar:
        return [m.name for m in tar.getmembers() if m.isfile()]


def env_without_git() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
