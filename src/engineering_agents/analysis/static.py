"""Parse ruff and mypy output and compute the findings a change introduced (diff-aware static checks)."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel

Tool = Literal["ruff", "mypy", "format"]
_MYPY = re.compile(
    r"^(?P<file>[^:\n]+?):(?P<line>\d+)(?::\d+)?: (?P<sev>error|note): (?P<msg>.*?)(?:\s+\[(?P<code>[\w-]+)\])?$"
)
_FORMAT = re.compile(r"^Would reformat: (?P<file>.+)$")


# Lint rules about style rather than correctness: reported as warnings (to the reviewer and in the PR), never a
# reason to reject a change on their own. Everything else — syntax, undefined or redefined names, likely bugs, type
# errors — blocks. Test files also get the assertion-style rules.
STYLE_CODES = {"E501", "E711", "E712", "E731", "E741", "F401", "F541", "F841", "I001", "I002", "B007"}
STYLE_PREFIXES = ("W", "UP")
STYLE_IN_TESTS = {"B011", "B017", "B018", "E402"}


def is_style(finding: Finding) -> bool:
    if finding.tool != "ruff":
        return False
    code = finding.code
    if code in STYLE_CODES or code.startswith(STYLE_PREFIXES):
        return True
    parts = finding.file.replace("\\", "/").split("/")
    in_tests = "tests" in parts[:-1] or parts[-1].startswith("test_") or parts[-1] == "conftest.py"
    return in_tests and code in STYLE_IN_TESTS


class Finding(BaseModel):
    tool: Tool
    file: str
    line: int = 0
    code: str = ""
    message: str

    def key(self) -> tuple[str, str, str, str]:
        """Identity that survives line shifts: the same problem in the same file."""
        return (self.tool, self.file, self.code, re.sub(r"\s+", " ", self.message).strip())

    def render(self) -> str:
        location = f"{self.file}:{self.line}" if self.line else self.file
        code = f" [{self.code}]" if self.code else ""
        return f"{self.tool}: {location}: {self.message}{code}"


def _norm(path: str, root_markers: Iterable[str] = ("/workspace/",)) -> str:
    path = path.replace("\\", "/")
    for marker in root_markers:
        if marker in path:
            path = path.split(marker, 1)[1]
    return path.lstrip("./") if path.startswith("./") else path


def parse_ruff_json(stdout: str) -> list[Finding]:
    text = stdout.strip()
    if not text:
        return []
    try:
        items = json.loads(text)
    except json.JSONDecodeError:
        return [Finding(tool="ruff", file="?", message=f"unparseable ruff output: {text[:200]}")]
    findings = []
    for item in items:
        location = item.get("location") or {}
        filename = _norm(item.get("filename") or "?")  # absolute; callers relativize() against the workdir
        findings.append(
            Finding(
                tool="ruff",
                file=filename,
                line=int(location.get("row") or 0),
                code=item.get("code") or "",
                message=item.get("message") or "",
            )
        )
    return findings


def relativize(findings: list[Finding], root: str) -> list[Finding]:
    root = root.replace("\\", "/").rstrip("/") + "/"
    return [f.model_copy(update={"file": f.file.replace("\\", "/").removeprefix(root)}) for f in findings]


def parse_mypy(stdout: str) -> list[Finding]:
    findings = []
    for line in stdout.splitlines():
        match = _MYPY.match(line.strip())
        if not match or match["sev"] != "error":
            continue
        findings.append(
            Finding(
                tool="mypy",
                file=_norm(match["file"]),
                line=int(match["line"]),
                code=match["code"] or "",
                message=match["msg"],
            )
        )
    return findings


def parse_format_check(stdout: str) -> list[Finding]:
    findings = []
    for line in stdout.splitlines():
        match = _FORMAT.match(line.strip())
        if match:
            findings.append(Finding(tool="format", file=_norm(match["file"]), message="file is not formatted"))
    return findings


def new_findings(baseline: Iterable[Finding], current: Iterable[Finding]) -> list[Finding]:
    """Findings in ``current`` that are not in ``baseline`` (multiset difference, line numbers ignored)."""
    remaining = Counter(f.key() for f in baseline)
    introduced = []
    for finding in current:
        key = finding.key()
        if remaining[key] > 0:
            remaining[key] -= 1
        else:
            introduced.append(finding)
    return introduced
