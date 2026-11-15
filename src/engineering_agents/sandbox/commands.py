"""Typed command builders. Agents never send command lines; tools build argv lists from validated parameters."""

from __future__ import annotations

import re
from collections.abc import Sequence

from engineering_agents.sandbox.base import REPORTS_DIR

JUNIT_PATH = f"{REPORTS_DIR}/junit.xml"
COVERAGE_PATH = f"{REPORTS_DIR}/coverage.json"
_SELECTOR = re.compile(r"^[A-Za-z0-9_./\-]+(\.py)?(::[A-Za-z0-9_\[\]\-.,=:/ ]+)*$")
_KEYWORD = re.compile(r"^[A-Za-z0-9_ ]{1,120}$")


class CommandError(ValueError):
    pass


def check_selector(selector: str) -> str:
    """A pytest selector: a workspace-relative path or node id. No options, no parent directories."""
    selector = selector.strip()
    if not selector or selector.startswith("-") or ".." in selector.split("::")[0].split("/"):
        raise CommandError(f"invalid test selector {selector!r}")
    if selector.startswith("/") or ":\\" in selector or not _SELECTOR.match(selector):
        raise CommandError(f"invalid test selector {selector!r}")
    return selector


def check_path(path: str) -> str:
    path = path.strip().replace("\\", "/")
    if not path or path.startswith(("-", "/")) or ".." in path.split("/") or ":" in path:
        raise CommandError(f"invalid path {path!r}")
    return path


def pytest_cmd(
    selection: Sequence[str] = (),
    *,
    keyword: str | None = None,
    coverage: bool = False,
    max_failures: int | None = None,
) -> list[str]:
    argv = ["python", "-m"]
    if coverage:
        argv += ["coverage", "run", "--branch", f"--data-file={REPORTS_DIR}/.coverage", "-m"]
    argv += [
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-o",
        "junit_family=xunit1",
        f"--junitxml={JUNIT_PATH}",
        "-rfE",
        "--tb=short",
        "--color=no",
    ]
    if keyword:
        if not _KEYWORD.match(keyword):
            raise CommandError(f"invalid -k expression {keyword!r}")
        argv += ["-k", keyword]
    if max_failures:
        argv += [f"--maxfail={int(max_failures)}"]
    argv += [check_selector(s) for s in selection]
    return argv


def coverage_json_cmd() -> list[str]:
    return ["python", "-m", "coverage", "json", f"--data-file={REPORTS_DIR}/.coverage", "-o", COVERAGE_PATH, "-q"]


def ruff_check_cmd(paths: Sequence[str] = (".",)) -> list[str]:
    return [
        "python",
        "-m",
        "ruff",
        "check",
        "--no-cache",
        "--output-format=json",
        "--exit-zero",
        *map(check_path, paths),
    ]


def ruff_format_check_cmd(paths: Sequence[str] = (".",)) -> list[str]:
    return ["python", "-m", "ruff", "format", "--no-cache", "--check", *map(check_path, paths)]


def mypy_cmd() -> list[str]:
    return [
        "python",
        "-m",
        "mypy",
        "--no-incremental",
        "--show-error-codes",
        "--no-color-output",
        "--no-error-summary",
        f"--cache-dir={REPORTS_DIR}/mypy",
    ]


def compileall_cmd() -> list[str]:
    return ["python", "-m", "compileall", "-q", "-x", r"(\.engineering-agents-reports|\.git|\.venv)", "."]


def import_cmd(module: str) -> list[str]:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", module):
        raise CommandError(f"invalid module name {module!r}")
    return ["python", "-c", "import importlib, sys; importlib.import_module(sys.argv[1])", module]
