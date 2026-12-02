"""Who may call which tool, and on which paths. Enforced here, for every call, whatever the model asks for."""

from __future__ import annotations

import fnmatch
import re
from typing import Any

from engineering_agents.analysis.diffcheck import PROTECTED
from engineering_agents.analysis.pyindex import is_test_file
from engineering_agents.tools.base import PolicyDenied, ToolContext, ToolSpec, canonical_path

READ = {
    "list_dir",
    "read_file",
    "search_code",
    "find_symbol",
    "outline",
    "find_references",
    "related_tests",
    "rank_files",
    "git_diff",
    "git_log",
}
EDIT = {"replace_in_file", "apply_patch", "create_file", "delete_file", "format_files"}
EXEC = {"run_tests", "run_lint", "run_typecheck", "run_python"}
SANDBOX_TOOLS = EXEC | {"format_files"}  # every tool that runs a command: only sandbox workers can execute them

AGENT_TOOLS: dict[str, set[str]] = {
    "intake": {"list_dir", "read_file", "search_code", "rank_files"},
    "repo_analysis": READ,
    "supervisor": {"list_dir", "read_file", "search_code", "find_symbol", "outline", "related_tests"},
    "implementation": READ | EDIT | {"run_tests", "run_lint", "run_python", "add_dependency"},
    "test_engineer": READ | EDIT | {"run_tests", "run_lint", "run_python"},
    "failure_analysis": READ | {"run_tests", "run_python"},
    "reviewer": READ,
    "security": READ,
    "engineer": READ | EDIT | {"run_tests", "run_lint", "run_typecheck", "run_python", "add_dependency"},
    "candidate": READ | EDIT | {"run_tests", "run_lint", "run_typecheck", "run_python", "add_dependency"},
}

DEPENDENCY_FILES = ("requirements*.txt", "*/requirements*.txt")


def _paths(args: Any) -> list[str]:
    paths: list[str] = []
    for name in ("path", "paths"):
        value = getattr(args, name, None)
        if isinstance(value, str):
            paths.append(value)
        elif isinstance(value, list):
            paths.extend(v for v in value if isinstance(v, str))
    return [canonical_path(p) for p in paths]


def patch_paths(patch: str) -> list[str]:
    return [path for path, _ in patch_targets(patch)]


def patch_targets(patch: str) -> list[tuple[str, bool]]:
    """(path, created) for every file a unified diff touches; created when the old side is /dev/null."""
    targets: dict[str, bool] = {}
    old_side = ""
    for line in patch.splitlines():
        if line.startswith("--- "):
            old_side = line[4:].split("\t")[0].strip()
        elif line.startswith("+++ "):
            new_side = line[4:].split("\t")[0].strip()
            for side in (old_side, new_side):
                if side and side != "/dev/null":
                    path = side[2:] if side.startswith(("a/", "b/")) else side
                    targets[path] = targets.get(path, False) or old_side == "/dev/null"
    return sorted(targets.items())


def patch_deletions(patch: str) -> list[str]:
    """Files a unified diff deletes (the new side is /dev/null)."""
    deleted: list[str] = []
    old_side = ""
    for line in patch.splitlines():
        if line.startswith("--- "):
            old_side = line[4:].split("\t")[0].strip()
        elif line.startswith("+++ ") and line[4:].split("\t")[0].strip() == "/dev/null" and old_side != "/dev/null":
            deleted.append(old_side[2:] if old_side.startswith("a/") else old_side)
    return deleted


def in_base(ctx: ToolContext, path: str) -> bool:
    """Whether the file exists in the task's base commit (as opposed to one created while working on the task).
    Compared without case: on a case-insensitive filesystem ``Tests/x.py`` is the same file as ``tests/x.py``."""
    wanted = path.casefold()
    return any(name.casefold() == wanted for name in ctx.store.list_files(ctx.repo, ctx.base_sha))


def _is_test(path: str) -> bool:
    return is_test_file(path.casefold())


def check_write_path(ctx: ToolContext, path: str, *, creating: bool) -> None:
    folded = path.casefold()
    if any(fnmatch.fnmatchcase(folded, p.casefold()) for p in PROTECTED) or ".git" in folded.split("/"):
        raise PolicyDenied(f"{path} is protected (CI / version control configuration)")
    if any(fnmatch.fnmatchcase(folded, p) for p in DEPENDENCY_FILES):
        raise PolicyDenied(f"{path} is managed by the add_dependency tool, which checks the internal package index")
    scope = ctx.scope
    if scope.unrestricted:
        return
    if scope.tests_only:
        if not _is_test(path):
            raise PolicyDenied(
                f"{ctx.agent} may only change test files; {path} is not a test file. If the code under test looks "
                "wrong, say so in your report: the implementation agent fixes code"
            )
        return
    if _is_test(path) and ctx.agent == "implementation" and path not in scope.files:
        # Tests belong to the Test Engineering agent. Found on the development runs: implementation agents wrote
        # scratch test files to try their change, could not remove them, and a broken one failed validation.
        raise PolicyDenied(
            f"{path} is a test file; the Test Engineering agent writes tests. To try your change out, use run_python."
        )
    if path in scope.files:
        return
    if not creating and not in_base(ctx, path) and _in_new_area(scope, path):
        return  # a file this task created may be edited again
    if creating and _in_new_area(scope, path):
        return
    allowed = ", ".join(scope.files + [d + "/" for d in scope.dirs]) or "nothing"
    raise PolicyDenied(f"{path} is outside this subtask's file scope ({allowed}); report it in needs_scope instead")


def _in_new_area(scope: Any, path: str) -> bool:
    return any(path.startswith(d.rstrip("/") + "/") for d in scope.dirs)


def check_delete(ctx: ToolContext, path: str) -> None:
    """Nobody deletes a test file of the base commit (an immediate refusal instead of a validation failure later);
    files created while working on the task may be removed again (scratch files)."""
    if _is_test(path) and in_base(ctx, path):
        raise PolicyDenied(f"{path} is an existing test file; deleting tests is not allowed")


def check_applied_changes(ctx: ToolContext, changes: list[tuple[str, str]]) -> None:
    """The authoritative check of a patch, on what it actually did to the working tree: renames, copies, quoted names
    and ``-p1`` path stripping are git's to interpret, so the (status, path) pairs come from git after applying."""
    for status, raw in changes:
        path = canonical_path(raw)
        if "D" in status:
            check_delete(ctx, path)
        check_write_path(ctx, path, creating=status == "??")


def authorize(ctx: ToolContext, spec: ToolSpec, args: Any) -> None:
    allowed = AGENT_TOOLS.get(ctx.agent, set())
    if spec.name not in allowed:
        raise PolicyDenied(f"agent {ctx.agent!r} may not use {spec.name}")
    if spec.category != "write":
        return
    if spec.name == "apply_patch":
        patch = getattr(args, "patch", "")
        if re.search(r"(?m)^(?:new file mode|new mode) 120000\b", patch):
            raise PolicyDenied("a patch may not create symbolic links")
        for path in patch_deletions(patch):
            check_delete(ctx, canonical_path(path))
        for path, created in patch_targets(patch):
            check_write_path(ctx, canonical_path(path), creating=created)
        return
    for path in _paths(args):
        if spec.name == "delete_file":
            check_delete(ctx, path)
        check_write_path(ctx, path, creating=spec.name == "create_file")
