"""Deterministic security checks on changed Python code, a secret scanner and a dependency diff.

The rules look only at lines the change added, so findings are about the patch, not about the repository's history.
The Security Review agent gets them as evidence; a model does not decide whether ``eval`` is dangerous.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass

SECRET_PATTERNS = [
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("llm_api_key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}\b")),
    ("openai_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9]{32,}\b")),
    (
        "hardcoded_secret",
        re.compile(r"(?i)\b(password|passwd|secret|api_?key|token|secret_?key)\b\s*[:=]\s*['\"][^'\"\s]{12,}['\"]"),
    ),
]
SECRET_NAMES = re.compile(r"(?i)(password|passwd|secret|token|signature|api_?key|digest|hmac)")


@dataclass(frozen=True)
class SecurityFinding:
    rule: str
    severity: str
    file: str
    line: int
    message: str

    def render(self) -> str:
        return f"[{self.severity}] {self.rule} {self.file}:{self.line} {self.message}"


def added_lines(diff_text: str) -> dict[str, set[int]]:
    """file -> line numbers (in the new file) added by a unified diff."""
    result: dict[str, set[int]] = {}
    current = ""
    line_no = 0
    for raw in diff_text.splitlines():
        if raw.startswith("+++ "):
            current = raw[6:].strip() if raw.startswith("+++ b/") else ""
            result.setdefault(current, set())
        elif raw.startswith("@@"):
            match = re.search(r"\+(\d+)(?:,(\d+))?", raw)
            line_no = int(match.group(1)) if match else 0
        elif current:
            if raw.startswith("+"):
                result[current].add(line_no)
                line_no += 1
            elif raw.startswith("-"):
                continue
            else:
                line_no += 1
    return {k: v for k, v in result.items() if k}


def _call_name(node: ast.Call) -> str:
    func = node.func
    parts = []
    while isinstance(func, ast.Attribute):
        parts.append(func.attr)
        func = func.value
    if isinstance(func, ast.Name):
        parts.append(func.id)
    return ".".join(reversed(parts))


def _is_dynamic_string(node: ast.AST) -> bool:
    if isinstance(node, ast.JoinedStr):
        return any(isinstance(v, ast.FormattedValue) for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add | ast.Mod):
        return True
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
        return True
    return False


def is_test_path(path: str) -> bool:
    parts = path.replace("\\", "/").split("/")
    name = parts[-1]
    return "tests" in parts[:-1] or name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"


def scan_python(path: str, source: str, lines: set[int] | None = None) -> list[SecurityFinding]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    findings: list[SecurityFinding] = []
    in_tests = is_test_path(path)  # asserts and == on tokens are how tests check things, not authorization

    def report(node: ast.AST, rule: str, severity: str, message: str) -> None:
        line = getattr(node, "lineno", 0)
        if lines is None or line in lines:
            findings.append(SecurityFinding(rule, severity, path, line, message))

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if name in ("eval", "exec", "compile"):
                report(node, "dynamic_code", "high", f"{name}() executes arbitrary code")
            elif name in ("os.system", "os.popen", "commands.getoutput"):
                report(node, "shell_command", "high", f"{name}() runs a shell command")
            elif name.startswith("subprocess.") and any(
                kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value for kw in node.keywords
            ):
                report(node, "shell_true", "high", "subprocess with shell=True")
            elif name in ("pickle.loads", "pickle.load", "marshal.loads", "shelve.open"):
                report(node, "unsafe_deserialization", "high", f"{name}() on untrusted data executes code")
            elif name == "yaml.load" and not any(kw.arg == "Loader" for kw in node.keywords):
                report(node, "unsafe_yaml", "high", "yaml.load without a safe Loader")
            elif (
                name.split(".")[-1] in ("execute", "text", "exec_driver_sql")
                and node.args
                and _is_dynamic_string(node.args[0])
            ):
                report(node, "sql_injection", "high", "SQL built from a formatted string")
            elif name.split(".")[-1] in ("md5", "sha1") and name.startswith("hashlib"):
                report(node, "weak_hash", "medium", f"{name} is not suitable for passwords or signatures")
            elif name.startswith(("requests.", "httpx.", "urllib.request.")) or name in ("urlopen", "socket.socket"):
                report(node, "network_access", "medium", f"{name}() adds outbound network access")
            elif name.startswith("random.") and name.split(".")[-1] in ("random", "randint", "choice", "getrandbits"):
                report(node, "insecure_random", "low", "random is not a CSPRNG; use secrets for tokens")
            elif name in ("os.path.join", "open", "Path") and any(
                isinstance(a, ast.Name) and a.id in ("filename", "path", "name", "file_name") for a in node.args
            ):
                report(node, "path_from_input", "medium", "file path built from a request value; validate it")
        elif (
            not in_tests
            and isinstance(node, ast.Compare)
            and any(isinstance(op, ast.Eq | ast.NotEq) for op in node.ops)
        ):
            names = [n.id for n in ast.walk(node) if isinstance(n, ast.Name)] + [
                n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)
            ]
            if any(SECRET_NAMES.search(n) for n in names) and not any(
                isinstance(c, ast.Constant) and c.value is None for c in [node.left, *node.comparators]
            ):
                report(node, "timing_unsafe_compare", "medium", "secret compared with ==; use hmac.compare_digest")
        elif isinstance(node, ast.Assert) and not in_tests:
            text = ast.unparse(node.test)
            if re.search(r"(?i)role|admin|auth|permission|owner", text):
                report(node, "assert_for_auth", "medium", "assert is removed with -O; do not use it for authorization")
    return findings


def scan_secrets(path: str, text: str, lines: set[int] | None = None) -> list[SecurityFinding]:
    findings = []
    for number, line in enumerate(text.splitlines(), start=1):
        if lines is not None and number not in lines:
            continue
        for rule, pattern in SECRET_PATTERNS:
            if pattern.search(line):
                findings.append(SecurityFinding(rule, "high", path, number, "possible secret in source"))
    return findings


SENSITIVE_PATHS = re.compile(
    r"(?i)(auth|security|login|password|token|crypto|session|permission|admin|invoice|upload|"
    r"download|file|path|sql|query|config|settings|requirements|pyproject)"
)


def touches_sensitive_area(changed: list[str], diff_text: str) -> bool:
    if any(SENSITIVE_PATHS.search(p) for p in changed):
        return True
    return bool(
        re.search(
            r"(?m)^\+.*\b(subprocess|eval|exec|open\(|os\.path|text\(|execute\(|hashlib|hmac|secrets)\b", diff_text
        )
    )


def dependency_changes(base: str, head: str) -> list[str]:
    """Pinned requirement lines added or changed between two requirements.txt versions."""

    def lines(text: str) -> set[str]:
        return {line.split("#")[0].strip().lower() for line in text.splitlines() if line.split("#")[0].strip()}

    return sorted(lines(head) - lines(base))
