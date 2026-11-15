"""Turn test, static and diff results into classified failures (the deterministic half of Failure Analysis).

Clear cases are decided here from the JUnit report, the traceback, the baseline and the change itself. Only failures
left as ambiguous (an assertion in a new test: is the code wrong or the test?) are handed to the LLM.
"""

from __future__ import annotations

import hashlib
import re

from engineering_agents.analysis.junit import TestCase, TestReport
from engineering_agents.analysis.pyindex import is_test_file
from engineering_agents.domain.models import Failure, FailureClass

FRAME = re.compile(r"^([\w./\-]+\.py):(\d+):", re.MULTILINE)
ERROR_LINE = re.compile(
    r"^E\s+([A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt|Warning)|AssertionError)\b:?\s?(.*)$", re.MULTILINE
)
MISSING_MODULE = re.compile(r"No module named '([\w.]+)'")


def fingerprint(*parts: str) -> str:
    text = "|".join(re.sub(r"\d+", "#", p) for p in parts)
    return hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()[:12]


def _frames(case: TestCase) -> list[tuple[str, int]]:
    return [(m.group(1), int(m.group(2))) for m in FRAME.finditer(case.text)]


def _error(case: TestCase) -> tuple[str, str]:
    match = ERROR_LINE.search(case.text)
    if match:
        return match.group(1), match.group(2).strip()[:300]
    head = case.message.split(":", 1)
    if len(head) == 2 and head[0].replace(".", "").isidentifier():
        return head[0], head[1].strip()[:300]
    return ("AssertionError" if case.outcome == "failed" else "Error"), case.message[:300]


def classify_case(
    case: TestCase,
    *,
    stage: str,
    baseline_failing: set[str],
    new_or_changed_tests: set[str],
    repo_modules: set[str],
) -> Failure:
    error_type, message = _error(case)
    frames = _frames(case)
    source_frames = [(f, line) for f, line in frames if not is_test_file(f) and not f.startswith(("/", "<"))]
    location = source_frames[-1] if source_frames else (frames[-1] if frames else (case.file, 0))
    test_file = case.file or case.nodeid.split("::")[0]
    fp = fingerprint(stage, case.nodeid, error_type, message[:120])
    excerpt = case.text[-1500:]

    def make(cls: FailureClass | None, reason: str) -> Failure:
        return Failure(
            fingerprint=fp,
            stage=stage,
            nodeid=case.nodeid,
            file=location[0],
            line=location[1],
            error_type=error_type,
            message=message,
            excerpt=excerpt,
            classification=cls,
            reason=reason,
        )

    if case.nodeid in baseline_failing:
        return make(FailureClass.PREEXISTING, "fails the same way on the base commit")
    missing = MISSING_MODULE.search(case.text + case.message)
    if missing and missing.group(1).split(".")[0] not in repo_modules:
        return make(
            FailureClass.ENVIRONMENT,
            f"third-party module {missing.group(1)} is not installed",
        )
    if error_type in ("Timeout", "TimeoutError") or "Timeout" in case.message:
        return make(FailureClass.TIMEOUT, "the test ran out of time")
    in_new_test = test_file in new_or_changed_tests
    if case.outcome == "error" and in_new_test:
        return make(
            FailureClass.TEST,
            "the new test errors before reaching an assertion (setup, fixture or import)",
        )
    if error_type in ("SyntaxError", "IndentationError", "ImportError", "ModuleNotFoundError", "NameError"):
        culprit = location[0]
        cls = FailureClass.TEST if is_test_file(culprit) and in_new_test else FailureClass.CODE
        return make(cls, f"{error_type} in {culprit}")
    if source_frames and error_type != "AssertionError":
        return make(FailureClass.CODE, f"{error_type} raised in {location[0]}")
    if not in_new_test:
        return make(
            FailureClass.CODE,
            "an existing test that passed on the base commit now fails (regression)",
        )
    # an assertion in a new test: most often the implementation is incomplete; the LLM may refine this
    return make(None, "assertion in a new test: code or test?")


def classify_report(
    report: TestReport,
    *,
    stage: str,
    baseline_failing: set[str],
    new_or_changed_tests: set[str],
    repo_modules: set[str],
) -> list[Failure]:
    return [
        classify_case(
            case,
            stage=stage,
            baseline_failing=baseline_failing,
            new_or_changed_tests=new_or_changed_tests,
            repo_modules=repo_modules,
        )
        for case in report.failing()
    ]


def infrastructure_failure(stage: str, detail: str, *, timed_out: bool = False, oom: bool = False) -> Failure:
    cls = FailureClass.TIMEOUT if (timed_out or oom) else FailureClass.ENVIRONMENT
    reason = "out of memory" if oom else ("time limit exceeded" if timed_out else "the command could not run")
    return Failure(
        fingerprint=fingerprint(stage, reason, detail[:80]),
        stage=stage,
        message=detail[:500],
        excerpt=detail[-1500:],
        classification=cls,
        reason=reason,
    )
