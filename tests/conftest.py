from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from engineering_agents.repo.gitutil import Git, init_bare, snapshot_directory
from engineering_agents.repo.store import RepoStore, WorkspaceManager

SAMPLE = {
    "app/__init__.py": "",
    "app/pricing.py": (
        "from decimal import Decimal\n\n\n"
        "def tax(amount: int, rate_bps: int) -> int:\n"
        "    return int(Decimal(amount) * rate_bps / 10_000)\n"
    ),
    "app/routes.py": (
        "from fastapi import APIRouter\n\nrouter = APIRouter(prefix='/auth')\n\n\n"
        "@router.post('/login')\ndef login() -> dict:\n    return {}\n"
    ),
    "tests/__init__.py": "",
    "tests/test_pricing.py": (
        "from app.pricing import tax\n\n\n"
        "def test_tax() -> None:\n    assert tax(100, 1900) == 19\n    assert tax(0, 1900) == 0\n"
    ),
    "requirements.txt": "fastapi==0.163.1\n",
    "README.md": "# sample\n",
}


@pytest.fixture
def make_repo(tmp_path: Path) -> Callable[..., tuple[RepoStore, str]]:
    def _make(files: dict[str, str] | None = None, name: str = "sample") -> tuple[RepoStore, str]:
        store = RepoStore(tmp_path / "repos")
        source = tmp_path / f"src-{name}"
        for rel, text in (files or SAMPLE).items():
            path = source / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        git_dir = store.git_dir(name)
        init_bare(git_dir)
        commit, _ = snapshot_directory(git_dir, source, "import")
        Git(git_dir=git_dir).run("update-ref", "refs/heads/main", commit)
        Git(git_dir=git_dir).run("symbolic-ref", "HEAD", "refs/heads/main")
        return store, commit

    return _make


@pytest.fixture
def workspaces(tmp_path: Path) -> Callable[[RepoStore], WorkspaceManager]:
    def _make(store: RepoStore) -> WorkspaceManager:
        return WorkspaceManager(store, tmp_path / "workspaces")

    return _make
