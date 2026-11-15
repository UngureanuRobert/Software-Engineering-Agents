from __future__ import annotations

import os
from pathlib import Path

import pytest

from engineering_agents.repo.gitutil import apply_patch, init_bare, snapshot_directory
from engineering_agents.repo.store import StoreError


def test_snapshot_is_deterministic(tmp_path: Path) -> None:
    source = tmp_path / "src"
    source.mkdir()
    (source / "a.txt").write_text("hello\n")
    first, tree1 = snapshot_directory(init_bare(tmp_path / "one.git").git_dir or tmp_path, source, "msg")
    second, tree2 = snapshot_directory(init_bare(tmp_path / "two.git").git_dir or tmp_path, source, "msg")
    assert first == second
    assert tree1 == tree2


def test_workspace_sync_and_checkpoint(make_repo, workspaces) -> None:
    store, base = make_repo()
    ws = workspaces(store).get("t1", "sample", "n1")
    ws.sync(base)
    assert (ws.path / "app" / "pricing.py").exists()
    (ws.path / "app" / "pricing.py").write_text("# changed\n", encoding="utf-8")
    one = ws.checkpoint(base, "edit", author="implementation")
    assert one != base
    assert [c.path for c in store.changed_files("sample", base, one)] == ["app/pricing.py"]
    # the same edit on the same parent gives the same commit (retry-safe)
    ws2 = workspaces(store).get("t1", "sample", "n2")
    ws2.sync(base)
    (ws2.path / "app" / "pricing.py").write_text("# changed\n", encoding="utf-8")
    assert ws2.checkpoint(base, "edit", author="implementation") == one
    # no change -> the parent itself
    assert ws2.checkpoint(one, "noop", author="implementation") == one


def test_sync_removes_untracked_files(make_repo, workspaces) -> None:
    store, base = make_repo()
    ws = workspaces(store).get("t1", "sample", "n1")
    ws.sync(base)
    (ws.path / "junk.txt").write_text("x")
    ws.marker.write_text("other")
    ws.sync(base)
    assert not (ws.path / "junk.txt").exists()


@pytest.mark.parametrize("bad", ["../escape.txt", "/etc/passwd", "C:/Windows/x", ".git/config", "a/../../b"])
def test_resolve_path_rejects_escapes(make_repo, workspaces, bad: str) -> None:
    store, base = make_repo()
    ws = workspaces(store).get("t1", "sample", "n1")
    ws.sync(base)
    with pytest.raises(StoreError):
        ws.resolve_path(bad, for_write=True)


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_resolve_path_rejects_symlink_writes(make_repo, workspaces, tmp_path: Path) -> None:
    store, base = make_repo()
    ws = workspaces(store).get("t1", "sample", "n1")
    ws.sync(base)
    (ws.path / "link").symlink_to(tmp_path)
    with pytest.raises(StoreError):
        ws.resolve_path("link/file.txt", for_write=True)


def test_three_way_merge(make_repo, workspaces) -> None:
    store, base = make_repo()
    manager = workspaces(store)
    a = manager.get("t", "sample", "a")
    a.sync(base)
    (a.path / "app" / "pricing.py").write_text("# a\n", encoding="utf-8")
    left = a.checkpoint(base, "left", author="x")
    b = manager.get("t", "sample", "b")
    b.sync(base)
    (b.path / "README.md").write_text("# b\n", encoding="utf-8")
    right = b.checkpoint(base, "right", author="x")
    merged = store.merge("sample", base, left, right)
    assert merged.ok
    c = manager.get("t", "sample", "c")
    c.sync(base)
    (c.path / "app" / "pricing.py").write_text("# c\n", encoding="utf-8")
    conflict = store.merge("sample", base, left, c.checkpoint(base, "c", author="x"))
    assert not conflict.ok
    assert conflict.conflicts == ("app/pricing.py",)


def test_apply_patch_inside_another_repository(tmp_path: Path) -> None:
    """A workspace that lives inside some other git repository must still apply paths relative to itself."""
    outer = tmp_path / "outer"
    outer.mkdir()
    os.system(f'git init -q "{outer}"')  # noqa: S605 - test setup
    inner = outer / "nested" / "ws"
    inner.mkdir(parents=True)
    (inner / "f.txt").write_bytes(b"one\n")
    patch = b"--- a/f.txt\n+++ b/f.txt\n@@ -1 +1 @@\n-one\n+two\n"
    apply_patch(inner, patch)
    assert (inner / "f.txt").read_bytes() == b"two\n"


def test_resolve_and_diff(make_repo) -> None:
    store, base = make_repo()
    assert store.resolve("sample", "main") == base
    with pytest.raises(StoreError):
        store.resolve("sample", "does-not-exist")
    with pytest.raises(StoreError):
        store.git_dir("../evil")
    assert "app/pricing.py" in store.list_files("sample", base)
    assert store.read_file("sample", base, "README.md") == b"# sample\n"
