"""Deterministic checks on a change: scope, test tampering, approval triggers, protected paths.

None of these depend on a model: they compare the base and the head trees file by file and AST by AST.
"""

from __future__ import annotations

import ast
import fnmatch
import re
from dataclasses import dataclass

from engineering_agents.analysis.pyindex import is_test_file

PROTECTED = (".github/*", ".git/*", "CODEOWNERS", ".gitlab-ci.yml", "Jenkinsfile")
CONFIG_PATTERNS = ("*.ini", "*.cfg", ".env*", "*/config.py", "config.py", "*/settings.py", "*.toml")
DEPENDENCY_FILES = (
    "requirements*.txt",
    "*/requirements*.txt",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "Pipfile*",
    "poetry.lock",
    "uv.lock",
)
MIGRATION_PATTERNS = ("migrations/versions/*", "*/migrations/versions/*", "alembic/versions/*")
SKIP_MARKERS = re.compile(r"pytest\.mark\.(skip|skipif|xfail)|pytest\.skip\(|unittest\.skip")


@dataclass(frozen=True)
class Flag:
    kind: str
    path: str
    detail: str = ""
    blocking: bool = False

    def render(self) -> str:
        return f"{self.kind}: {self.path}{' - ' + self.detail if self.detail else ''}"


def _matches(path: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatch(path, p) for p in patterns)


def _tests_and_asserts(source: str) -> dict[str, tuple[int, bool]]:
    """test function name -> (number of assert-like statements, skip/xfail marker present)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    out: dict[str, tuple[int, bool]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test"):
            asserts = 0
            for inner in ast.walk(node):
                if isinstance(inner, ast.Assert):
                    asserts += 1
                elif isinstance(inner, ast.Call):
                    func = inner.func
                    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                    if name in ("raises", "assertEqual", "assertTrue", "assertRaises", "approx", "fail"):
                        asserts += 1
            decorators = " ".join(ast.unparse(d) for d in node.decorator_list)
            body = ast.unparse(node)
            skipped = bool(SKIP_MARKERS.search(decorators)) or "pytest.skip(" in body
            out[node.name] = (asserts, skipped)
    return out


def find_test_tampering(base: dict[str, str], head: dict[str, str], *, allow_changes: bool = False) -> list[Flag]:
    """Flags for existing tests that were deleted, skipped or weakened (fewer assertions) by the change."""
    flags: list[Flag] = []
    for path, old in base.items():
        if not (is_test_file(path) and path.endswith(".py")) or path.endswith("conftest.py"):
            continue
        new = head.get(path)
        if new is None:
            flags.append(Flag("test_file_deleted", path, blocking=not allow_changes))
            continue
        if new == old:
            continue
        before, after = _tests_and_asserts(old), _tests_and_asserts(new)
        for name, (asserts, skipped) in before.items():
            if name not in after:
                flags.append(Flag("test_removed", path, name, blocking=not allow_changes))
                continue
            new_asserts, new_skipped = after[name]
            if new_skipped and not skipped:
                flags.append(Flag("test_skipped", path, name, blocking=True))
            elif new_asserts < asserts:
                flags.append(
                    Flag(
                        "test_weakened",
                        path,
                        f"{name}: {asserts} -> {new_asserts} assertions",
                        blocking=not allow_changes,
                    )
                )
        flags.append(Flag("test_modified", path, "existing test file changed", blocking=False))
    if "conftest.py" in base or any(p.endswith("/conftest.py") for p in base):
        for path in [p for p in base if p.endswith("conftest.py")]:
            if head.get(path) is None:
                flags.append(Flag("test_file_deleted", path, blocking=True))
    return flags


def approvals_needed(changed: list[str], base: dict[str, str], head: dict[str, str]) -> list[str]:
    kinds: list[str] = []
    for path in changed:
        if _matches(path, MIGRATION_PATTERNS) and path.endswith(".py"):
            kinds.append("schema_migration")
        elif _matches(path, DEPENDENCY_FILES):
            if path == "pyproject.toml":
                if _dependency_block(base.get(path, "")) != _dependency_block(head.get(path, "")):
                    kinds.append("dependency_change")
            else:
                kinds.append("dependency_change")
        elif _matches(path, CONFIG_PATTERNS) and not path.endswith("pyproject.toml"):
            kinds.append("config_change")
    return sorted(set(kinds))


def _dependency_block(pyproject: str) -> str:
    match = re.search(r"(?ms)^dependencies\s*=\s*\[.*?\]", pyproject)
    optional = re.search(r"(?ms)^\[project\.optional-dependencies\].*?(?=^\[|\Z)", pyproject)
    return (match.group(0) if match else "") + (optional.group(0) if optional else "")


def scope_violations(changed: list[str], allowed: list[str], allowed_dirs: list[str]) -> list[str]:
    """Changed files outside the plan's file scope (tests are always allowed)."""
    if not allowed and not allowed_dirs:
        return []
    out = []
    for path in changed:
        if is_test_file(path) or path in allowed:
            continue
        if any(path.startswith(d.rstrip("/") + "/") for d in allowed_dirs):
            continue
        out.append(path)
    return out


def protected_changes(changed: list[str]) -> list[str]:
    return [p for p in changed if _matches(p, PROTECTED)]


def check_change(
    changed: list[str],
    base: dict[str, str],
    head: dict[str, str],
    *,
    allowed: list[str] | None = None,
    allowed_dirs: list[str] | None = None,
    allow_test_changes: bool = False,
    max_changed_files: int = 25,
) -> list[Flag]:
    flags = find_test_tampering(base, head, allow_changes=allow_test_changes)
    for path in protected_changes(changed):
        flags.append(Flag("protected_path", path, "CI/VCS configuration may not be changed", blocking=True))
    for path in scope_violations(changed, allowed or [], allowed_dirs or []):
        flags.append(Flag("out_of_scope", path, "not in the plan's file scope", blocking=False))
    if len(changed) > max_changed_files:
        flags.append(Flag("large_change", f"{len(changed)} files", "unusually large diff", blocking=False))
    return flags
