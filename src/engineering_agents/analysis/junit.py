"""Parse pytest JUnit XML (xunit1 family, which records the test file) into structured results."""

from __future__ import annotations

from typing import Literal
from xml.etree import ElementTree

from pydantic import BaseModel, Field

Outcome = Literal["passed", "failed", "error", "skipped"]
MAX_TEXT = 4_000


class TestCase(BaseModel):
    __test__ = False  # not a pytest test class

    nodeid: str
    file: str
    name: str
    outcome: Outcome
    message: str = ""
    text: str = ""
    duration_s: float = 0.0


class TestReport(BaseModel):
    __test__ = False

    cases: list[TestCase] = Field(default_factory=list)
    parse_error: str | None = None

    @property
    def total(self) -> int:
        return len(self.cases)

    def count(self, outcome: Outcome) -> int:
        return sum(1 for c in self.cases if c.outcome == outcome)

    @property
    def passed(self) -> int:
        return self.count("passed")

    @property
    def failed(self) -> int:
        return self.count("failed") + self.count("error")

    def failing(self) -> list[TestCase]:
        return [c for c in self.cases if c.outcome in ("failed", "error")]

    def failing_ids(self) -> set[str]:
        return {c.nodeid for c in self.failing()}

    def passed_ids(self) -> set[str]:
        return {c.nodeid for c in self.cases if c.outcome == "passed"}

    def summary(self) -> str:
        return (
            f"{self.passed} passed, {self.count('failed')} failed, {self.count('error')} errors, "
            f"{self.count('skipped')} skipped"
        )


def _nodeid(case: ElementTree.Element) -> tuple[str, str]:
    name = case.get("name", "")
    file = (case.get("file") or "").replace("\\", "/")
    classname = case.get("classname", "")
    if file:
        module = file[:-3].replace("/", ".") if file.endswith(".py") else file.replace("/", ".")
        rest = classname[len(module) :].lstrip(".") if classname.startswith(module) else ""
        parts = [file, *([p for p in rest.split(".") if p]), name]
        return "::".join(parts), file
    # collection errors and older reports: best effort from the class name
    guess = classname.replace(".", "/") + ".py" if classname else name
    return f"{guess}::{name}" if classname else name, guess


def parse_junit(data: bytes | None) -> TestReport:
    if not data:
        return TestReport(parse_error="no JUnit report was produced")
    try:
        root = ElementTree.fromstring(data)  # noqa: S314 - produced by pytest inside the sandbox, size-bounded
    except ElementTree.ParseError as exc:
        return TestReport(parse_error=f"invalid JUnit XML: {exc}")
    cases: list[TestCase] = []
    for element in root.iter("testcase"):
        nodeid, file = _nodeid(element)
        outcome: Outcome = "passed"
        message = text = ""
        for child in element:
            tag = child.tag
            if tag in ("failure", "error", "skipped"):
                outcome = "failed" if tag == "failure" else ("error" if tag == "error" else "skipped")
                message = (child.get("message") or "")[:500]
                text = (child.text or "")[:MAX_TEXT]
                break
        cases.append(
            TestCase(
                nodeid=nodeid,
                file=file,
                name=element.get("name", ""),
                outcome=outcome,
                message=message,
                text=text,
                duration_s=float(element.get("time") or 0),
            )
        )
    return TestReport(cases=cases)
