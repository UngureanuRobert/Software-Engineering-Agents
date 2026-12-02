"""Ensemble mode: which candidate change to deliver, decided by execution alone (no model judges it).

Several engineers resolve the issue independently and validate their own change (their own tests, the whole visible
suite, lint and types, fail-to-pass). In parallel the Test Engineering agent writes tests from the specification
without seeing any implementation. Those independent tests then rank the valid candidates instead of blocking them:

- a test that already passes on the base commit says nothing about the change: it is ignored;
- a test that fails on the base and that no valid candidate passes is *suspect*: on the development runs a wrong
  expectation in such tests (an error message, a rounding, a mock) blocked correct code in 7 of 9 escalated tasks;
- the others are *credible*: some independent implementation agrees with them. A candidate scores one point for each
  credible test it passes.

Ties go to the change that asks for no approval the intake did not foresee (a configuration or schema change nobody
asked for is scope creep), then to the change that touches fewer files, then to the earlier candidate (the first one
runs at the configured temperature, the others are sampled).
"""

from __future__ import annotations

from engineering_agents.analysis.pyindex import is_test_file
from engineering_agents.domain.models import Candidate, TaskState


def is_valid(candidate: Candidate) -> bool:
    report = candidate.validation
    return bool(candidate.tree and report is not None and report.ok and report.tree == candidate.tree)


def valid_candidates(state: TaskState) -> list[Candidate]:
    return [c for c in state.candidates if is_valid(c) and c.lane not in state.rejected_candidates]


def credible_tests(state: TaskState, candidates: list[Candidate]) -> list[str]:
    passed = {t for c in candidates for t in c.blind_passed}
    return sorted(t for t in state.blind_informative if t in passed)


def unexpected_approvals(state: TaskState, candidate: Candidate) -> int:
    expected = set(state.intake.risks) if state.intake else set()
    needed = candidate.validation.approvals_needed if candidate.validation else []
    return sum(1 for kind in needed if kind not in expected)


def changed_source_files(candidate: Candidate) -> int:
    report = candidate.validation
    return sum(1 for p in (report.changed_files if report else []) if not is_test_file(p))


def ranking(state: TaskState) -> list[tuple[Candidate, int]]:
    """The valid candidates, best first, with the number of credible independent tests each passes."""
    candidates = valid_candidates(state)
    credible = set(credible_tests(state, candidates))
    order = {c.lane: i for i, c in enumerate(state.candidates)}
    scored = [(c, len(credible & set(c.blind_passed))) for c in candidates]
    scored.sort(
        key=lambda item: (
            -item[1],
            unexpected_approvals(state, item[0]),
            len(item[0].validation.approvals_needed if item[0].validation else []),
            changed_source_files(item[0]),
            order[item[0].lane],
        )
    )
    return scored


def missed_credible(state: TaskState, candidate: Candidate) -> list[str]:
    """Credible independent tests this candidate fails: another valid candidate passes them."""
    credible = credible_tests(state, valid_candidates(state))
    return [t for t in credible if t not in candidate.blind_passed]


def blocking_count(candidate: Candidate) -> int:
    report = candidate.validation
    if report is None:
        return 1_000
    return sum(1 for f in report.failures if f.classification not in ("preexisting", "flaky"))
