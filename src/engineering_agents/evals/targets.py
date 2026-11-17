"""Target repositories: materialise a task's base tree and build its benchmark repository.

The benchmark repository of a task contains exactly one commit (an orphan root commit) holding the base tree. The
history that contains the fix does not exist in it, so no git command can reveal the solution.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from engineering_agents.evals.tasks import ROOT, TaskSpec
from engineering_agents.repo.gitutil import Git, apply_patch, init_bare, remove_tree, snapshot_directory

TARGETS_DIR = ROOT / "targets"
WHEELHOUSE_DIR = TARGETS_DIR / "wheelhouse"
IGNORED = shutil.ignore_patterns(
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "*.pyc",
    "*.db",
    ".coverage",
    "invoices",
    "*.egg-info",
    ".venv",
    "venv",
    "node_modules",
)


def target_source(repo: str) -> Path:
    path = TARGETS_DIR / repo
    if not (path / "pyproject.toml").exists():
        raise ValueError(f"unknown target repository {repo!r}")
    return path


def materialize(repo: str, dest: Path, *, base_patch: Path | None = None, extra_patches: tuple[Path, ...] = ()) -> Path:
    """Copy the target's main state to ``dest`` and apply the task's base patch (and any extra patches)."""
    remove_tree(dest)
    shutil.copytree(target_source(repo), dest, ignore=IGNORED)
    if base_patch is not None:
        apply_patch(dest, base_patch)
    for patch in extra_patches:
        apply_patch(dest, patch)
    return dest


def build_task_repository(
    task: TaskSpec, store_dir: Path, scratch: Path, *, name: str | None = None
) -> tuple[Path, str]:
    """Create ``<store_dir>/<name or task.id>.git`` with a single orphan commit of the base tree on ``main``.

    Benchmark runs give every task run its own ``name``: runs executing at the same time (several modes in
    parallel, or several runs of one task) must never rebuild a repository another one is using."""
    tree_dir = materialize(task.repo, scratch / f"{name or task.id}-base", base_patch=task.base_patch)
    git_dir = store_dir / f"{name or task.id}.git"
    remove_tree(git_dir)
    init_bare(git_dir)
    commit, _tree = snapshot_directory(git_dir, tree_dir, f"Import {task.repo} for task {task.id}")
    Git(git_dir=git_dir).run("update-ref", "refs/heads/main", commit)
    Git(git_dir=git_dir).run("symbolic-ref", "HEAD", "refs/heads/main")
    remove_tree(tree_dir)
    return git_dir, commit
