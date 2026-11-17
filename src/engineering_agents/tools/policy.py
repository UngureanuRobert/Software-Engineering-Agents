"""Who may call which tool, and on which paths. Enforced here, for every call, whatever the model asks for."""

from __future__ import annotations

import fnmatch
from typing import Any

from engineering_agents.analysis.diffcheck import PROTECTED
from engineering_agents.analysis.pyindex import is_test_file
from engineering_agents.tools.base import PolicyDenied, ToolContext, ToolSpec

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

AGENT_TOOLS: dict[str, set[str]] = {
    "intake": {"list_dir", "read_file", "search_code", "rank_files"},
    "repo_analysis": READ,
    "supervisor": {"list_dir", "read_file", "search_code", "find_symbol", "outline", "related_tests"},
    "implementation": READ | EDIT | {"run_tests", "run_lint", "add_dependency"},
    "test_engineer": READ | EDIT | {"run_tests", "run_lint"},
    "failure_analysis": READ | {"run_tests"},
    "reviewer": READ,
    "security": READ,
    "engineer": READ | EDIT | {"run_tests", "run_lint", "run_typecheck", "add_dependency"},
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
    return [
        p.strip().replace("\\", "/").lstrip("./") if p.startswith("./") else p.strip().replace("\\", "/") for p in paths
    ]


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


def check_write_path(ctx: ToolContext, path: str, *, creating: bool) -> None:
    if any(fnmatch.fnmatch(path, p) for p in PROTECTED) or path.startswith(".git/") or path == ".git":
        raise PolicyDenied(f"{path} is protected (CI / version control configuration)")
    if any(fnmatch.fnmatch(path, p) for p in DEPENDENCY_FILES):
        raise PolicyDenied(f"{path} is managed by the add_dependency tool, which checks the internal package index")
    scope = ctx.scope
    if scope.unrestricted:
        return
    if scope.tests_only:
        if not is_test_file(path):
            raise PolicyDenied(f"{ctx.agent} may only change test files; {path} is not a test file")
        return
    if is_test_file(path) and ctx.agent == "implementation" and path not in scope.files and not creating:
        # the implementation agent may add tests next to its change but does not edit existing ones
        raise PolicyDenied(f"{path} is an existing test; the Test Engineering agent owns tests")
    if path in scope.files:
        return
    if creating and any(path.startswith(d.rstrip("/") + "/") for d in scope.dirs):
        return
    if creating and is_test_file(path):
        return
    allowed = ", ".join(scope.files + [d + "/" for d in scope.dirs]) or "nothing"
    raise PolicyDenied(f"{path} is outside this subtask's file scope ({allowed}); report it in needs_scope instead")


def authorize(ctx: ToolContext, spec: ToolSpec, args: Any) -> None:
    allowed = AGENT_TOOLS.get(ctx.agent, set())
    if spec.name not in allowed:
        raise PolicyDenied(f"agent {ctx.agent!r} may not use {spec.name}")
    if spec.category != "write":
        return
    if spec.name == "apply_patch":
        for path, created in patch_targets(getattr(args, "patch", "")):
            check_write_path(ctx, path, creating=created)
        return
    for path in _paths(args):
        check_write_path(ctx, path, creating=spec.name == "create_file")
