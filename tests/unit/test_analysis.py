from __future__ import annotations

import pytest

from engineering_agents.analysis.diffcheck import approvals_needed, check_change, find_test_tampering, scope_violations
from engineering_agents.analysis.failures import classify_case
from engineering_agents.analysis.junit import TestCase, parse_junit
from engineering_agents.analysis.pyindex import RepoIndex, outline_source, references
from engineering_agents.analysis.security import added_lines, dependency_changes, scan_python, scan_secrets
from engineering_agents.analysis.static import Finding, new_findings, parse_mypy, parse_ruff_json, relativize
from engineering_agents.domain.models import FailureClass
from tests.conftest import SAMPLE

JUNIT = b"""<?xml version="1.0"?><testsuites><testsuite>
<testcase classname="tests.test_a" file="tests/test_a.py" name="test_ok" time="0.01"/>
<testcase classname="tests.test_a.TestX" file="tests/test_a.py" name="test_param[1-2]" time="0.01">
  <failure message="AssertionError: assert 1 == 2">tests/test_a.py:9: in test_param
E   AssertionError: assert 1 == 2</failure></testcase>
<testcase classname="tests.test_b" file="tests/test_b.py" name="test_skip"><skipped message="nope"/></testcase>
</testsuite></testsuites>"""


def test_parse_junit_node_ids() -> None:
    report = parse_junit(JUNIT)
    assert report.total == 3
    assert report.passed == 1
    assert report.failing_ids() == {"tests/test_a.py::TestX::test_param[1-2]"}
    assert report.count("skipped") == 1
    assert parse_junit(b"").parse_error
    assert parse_junit(b"<not xml").parse_error


def test_static_parsers_and_new_findings() -> None:
    ruff = '[{"filename": "/workspace/app/x.py", "location": {"row": 3}, "code": "F401", "message": "unused"}]'
    findings = relativize(parse_ruff_json(ruff), "/workspace")
    assert findings[0].file == "app/x.py"
    mypy = parse_mypy("app/x.py:12: error: Incompatible types  [assignment]\napp/x.py:1: note: hint")
    assert [(f.file, f.line, f.code) for f in mypy] == [("app/x.py", 12, "assignment")]
    base = [Finding(tool="ruff", file="app/x.py", line=3, code="F401", message="unused")]
    moved = [Finding(tool="ruff", file="app/x.py", line=9, code="F401", message="unused")]
    extra = [*moved, Finding(tool="ruff", file="app/x.py", line=10, code="F401", message="unused")]
    assert new_findings(base, moved) == []
    assert len(new_findings(base, extra)) == 1


def test_tampering_detection() -> None:
    old = "def test_a():\n    assert f() == 1\n    assert g() == 2\n\ndef test_b():\n    assert True\n"
    removed = "def test_a():\n    assert f() == 1\n    assert g() == 2\n"
    weakened = "def test_a():\n    assert f() == 1\n\ndef test_b():\n    assert True\n"
    skipped = (
        "import pytest\n\n@pytest.mark.skip\ndef test_a():\n    assert f() == 1\n    assert g() == 2\n\n"
        "def test_b():\n    assert True\n"
    )
    kinds = lambda flags: sorted({f.kind for f in flags if f.kind != "test_modified"})  # noqa: E731
    assert kinds(find_test_tampering({"tests/test_x.py": old}, {"tests/test_x.py": removed})) == ["test_removed"]
    assert kinds(find_test_tampering({"tests/test_x.py": old}, {"tests/test_x.py": weakened})) == ["test_weakened"]
    assert kinds(find_test_tampering({"tests/test_x.py": old}, {"tests/test_x.py": skipped})) == ["test_skipped"]
    assert kinds(find_test_tampering({"tests/test_x.py": old}, {})) == ["test_file_deleted"]
    assert all(
        not f.blocking
        for f in find_test_tampering({"tests/test_x.py": old}, {"tests/test_x.py": weakened}, allow_changes=True)
    )


def test_approvals_and_scope() -> None:
    py_old = '[project]\ndependencies = ["a>=1"]\n[tool.x]\ny = 1\n'
    py_new = '[project]\ndependencies = ["a>=2"]\n[tool.x]\ny = 1\n'
    py_tool = '[project]\ndependencies = ["a>=1"]\n[tool.x]\ny = 2\n'
    assert approvals_needed(["requirements.txt"], {}, {}) == ["dependency_change"]
    assert approvals_needed(["pyproject.toml"], {"pyproject.toml": py_old}, {"pyproject.toml": py_new}) == [
        "dependency_change"
    ]
    assert approvals_needed(["pyproject.toml"], {"pyproject.toml": py_old}, {"pyproject.toml": py_tool}) == []
    assert approvals_needed(["migrations/versions/0003_x.py"], {}, {}) == ["schema_migration"]
    assert approvals_needed(["app/config.py"], {}, {}) == ["config_change"]
    assert scope_violations(["app/a.py", "app/b.py", "tests/test_a.py", "app/new/x.py"], ["app/a.py"], ["app/new"]) == [
        "app/b.py"
    ]
    flags = check_change([".github/workflows/ci.yml"], {}, {})
    assert flags[0].kind == "protected_path" and flags[0].blocking


def test_security_rules() -> None:
    code = (
        "import subprocess, pickle, hashlib\n"
        "def f(user, token, given):\n"
        "    eval(user)\n"
        "    subprocess.run(user, shell=True)\n"
        "    db.execute(f'select * from t where id={user}')\n"
        "    pickle.loads(user)\n"
        "    if token == given:\n"
        "        return hashlib.md5(user).hexdigest()\n"
    )
    rules = {f.rule for f in scan_python("app/x.py", code)}
    assert {
        "dynamic_code",
        "shell_true",
        "sql_injection",
        "unsafe_deserialization",
        "timing_unsafe_compare",
        "weak_hash",
    } <= rules
    assert scan_python("app/x.py", code, lines={3}) and all(f.line == 3 for f in scan_python("app/x.py", code, {3}))
    auth = "def check(user):\n    assert user.role == 'admin'\n    return user.token == 'x'\n"
    assert {f.rule for f in scan_python("app/perms.py", auth)} == {"assert_for_auth", "timing_unsafe_compare"}
    # the same code in a test is how tests check things (found by the review benchmark: a false alarm on clean fixes)
    assert scan_python("tests/test_perms.py", auth) == [] and scan_python("app/test_x.py", auth) == []
    assert scan_python("tests/test_x.py", "eval(x)\n")  # dangerous calls are still reported in tests
    assert scan_secrets("a.py", 'API_KEY = "abcdefghijklmnopqrstuvwxyz"\n')
    diff = "--- a/x.py\n+++ b/x.py\n@@ -1,2 +1,3 @@\n a\n+b\n c\n"
    assert added_lines(diff) == {"x.py": {2}}
    assert dependency_changes("a==1\nb==2\n", "a==1\nb==3\n") == ["b==3"]


def case(nodeid: str, outcome: str = "failed", text: str = "", message: str = "") -> TestCase:
    return TestCase(
        nodeid=nodeid,
        file=nodeid.split("::")[0],
        name=nodeid.split("::")[-1],
        outcome=outcome,  # type: ignore[arg-type]
        message=message,
        text=text,
    )


def classify(c: TestCase, *, baseline: set[str] | None = None, new: set[str] | None = None):
    return classify_case(
        c,
        stage="suite",
        baseline_failing=baseline or set(),
        new_or_changed_tests=new or set(),
        repo_modules={"app", "tests"},
    )


def test_failure_classification() -> None:
    assertion = "tests/test_n.py:5: in test_x\n    assert f() == 2\nE   AssertionError: assert 1 == 2"
    assert (
        classify(case("tests/test_o.py::t"), baseline={"tests/test_o.py::t"}).classification == FailureClass.PREEXISTING
    )
    env = case("tests/test_n.py::t", "error", "E   ModuleNotFoundError: No module named 'requests'")
    assert classify(env).classification == FailureClass.ENVIRONMENT
    fixture = case("tests/test_n.py::t", "error", "E   fixture 'nope' not found")
    assert classify(fixture, new={"tests/test_n.py"}).classification == FailureClass.TEST
    regression = case("tests/test_old.py::t", "failed", assertion)
    assert classify(regression).classification == FailureClass.CODE
    ambiguous = case("tests/test_n.py::t", "failed", assertion)
    assert classify(ambiguous, new={"tests/test_n.py"}).classification is None
    crash = case("tests/test_n.py::t", "failed", "app/x.py:10: in f\nE   KeyError: 'eur'")
    failure = classify(crash, new={"tests/test_n.py"})
    assert failure.classification == FailureClass.CODE and failure.file == "app/x.py" and failure.line == 10
    assert classify(regression).fingerprint == classify(case("tests/test_old.py::t", "failed", assertion)).fingerprint


def test_repo_index() -> None:
    index = RepoIndex({k: v for k, v in SAMPLE.items() if k.endswith(".py")})
    assert [s.qualname for s in index.find_symbol("tax")] == ["tax"]
    assert index.tests_for(["app/pricing.py"]) == ["tests/test_pricing.py"]
    ranked = index.rank("POST /auth/login returns 500 when the body is empty")
    assert ranked[0][0] == "app/routes.py"
    assert "route:/auth/login" in ranked[0][2]
    assert index.packages() == ["app"]
    assert references({"a.py": "x = tax(1)\n# tax in a comment\n"}, "tax") == [("a.py", 1, "x = tax(1)")]
    symbols = outline_source("class A:\n    def m(self, x: int) -> int:\n        return x\nLIMIT = 3\n")
    assert [(s.qualname, s.kind) for s in symbols] == [("A", "class"), ("A.m", "method"), ("LIMIT", "constant")]


@pytest.mark.parametrize("path", ["tests/test_a.py", "pkg/tests/x.py", "test_b.py", "conftest.py"])
def test_is_test_file(path: str) -> None:
    from engineering_agents.analysis.pyindex import is_test_file

    assert is_test_file(path)


def test_style_findings_are_warnings_and_correctness_findings_block() -> None:
    from engineering_agents.analysis.static import Finding, is_style

    def ruff(code: str, file: str = "app/x.py") -> Finding:
        return Finding(tool="ruff", file=file, code=code, message="m")

    # found on the first GPU run: a correct, fully tested fix stayed undeliverable because of line length and
    # import order in a new test file
    assert all(is_style(ruff(c)) for c in ("E501", "I001", "F401", "B007", "UP035", "W291"))
    assert is_style(ruff("B011", "tests/test_x.py")) and not is_style(ruff("B011", "app/x.py"))
    assert not any(is_style(ruff(c)) for c in ("F821", "F811", "E999", "B006", "B023", "E722"))
    assert not is_style(Finding(tool="mypy", file="app/x.py", code="arg-type", message="m"))
