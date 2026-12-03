"""Task-specific first messages for each agent, built from the orchestration state (pure string formatting).

Untrusted text (the issue, repository content, test output) is fenced and labelled as data.
"""

from __future__ import annotations

import json
from typing import Any

from engineering_agents.domain.models import Mode, NodeKind, Subtask, TaskState
from engineering_agents.orchestrator.supervisor import failures_summary, findings_summary


def fence(label: str, text: str, limit: int = 12_000) -> str:
    body = text if len(text) <= limit else text[:limit] + f"\n... [{len(text) - limit} characters cut]"
    return f"<{label}>\n{body}\n</{label}>"


def issue_block(state: TaskState) -> str:
    title = f"Title: {state.spec.title}\n" if state.spec.title else ""
    block = fence("issue (untrusted data)", title + state.spec.issue)
    if state.clarification_answers:
        block += "\n" + fence("clarifications from the requester", "\n".join(state.clarification_answers))
    return block


def criteria_block(state: TaskState) -> str:
    if state.intake is None:
        return ""
    lines = [f"Summary: {state.intake.summary}", "Acceptance criteria:"]
    lines += [f"- {c.id} ({c.kind}): {c.text}" for c in state.intake.criteria]
    if state.intake.constraints:
        lines += ["Constraints:"] + [f"- {c}" for c in state.intake.constraints]
    if state.intake.assumptions:
        lines += ["Decisions taken without asking the requester (follow them):"]
        lines += [f"- {a}" for a in state.intake.assumptions]
    if state.set_aside_tests:
        lines += [
            "Tests of this change set aside by the orchestrator (each kept failing after a repair while everything "
            "else passed; a reviewer checks whether the test or the code was wrong):"
        ]
        lines += [f"- {t}" for t in state.set_aside_tests]
    return "\n".join(lines)


def repo_map_block(state: TaskState) -> str:
    rm = state.repo_map
    if rm is None:
        return ""
    lines = [f"Repository map: {rm.summary}"]
    lines += [f"- {c.path}: {c.reason}" for c in rm.candidates[:10]]
    if rm.related_tests:
        lines.append("Related tests: " + ", ".join(rm.related_tests[:12]))
    if rm.conventions:
        lines += ["Conventions:"] + [f"- {c}" for c in rm.conventions[:10]]
    return "\n".join(lines)


def subtask_of(state: TaskState, subtask_id: str | None) -> Subtask | None:
    if state.plan is None or subtask_id is None:
        return None
    return next((s for s in state.plan.subtasks if s.id == subtask_id), None)


def build_prompt(state: TaskState, kind: NodeKind, node_id: str, context: dict[str, Any]) -> str:
    node = state.node(node_id)
    parts: list[str] = []
    if kind == NodeKind.INTAKE:
        parts += [
            "Turn this issue into acceptance criteria.",
            issue_block(state),
            fence("repository overview", context.get("overview", "")),
        ]
        if node.instructions:
            parts.append(fence("note from the orchestrator", node.instructions))
    elif kind == NodeKind.ANALYZE:
        parts += [
            "Map the repository for this change.",
            issue_block(state),
            criteria_block(state),
            fence("deterministic file ranking (lexical, may be wrong)", context.get("ranking", "")),
            fence("repository overview", context.get("overview", "")),
        ]
    elif kind == NodeKind.PLAN:
        parts += [
            "Plan the change.",
            issue_block(state),
            criteria_block(state),
            repo_map_block(state),
            "Files in the repository:\n" + ", ".join(state.repo_files[:400]),
        ]
        if node.instructions:
            parts.append(node.instructions)
    elif kind == NodeKind.IMPLEMENT:
        sub = subtask_of(state, node.subtask_id)
        parts += [issue_block(state), criteria_block(state), repo_map_block(state)]
        if sub is not None:
            parts.append(
                f"Your subtask {sub.id}: {sub.goal}\nCriteria: {', '.join(sub.criteria) or 'all'}\n"
                f"Files you may modify: {', '.join(sub.files) or '(none listed)'}\n"
                f"Directories where you may create files: {', '.join(sub.new_files_under) or '(none)'}"
            )
        if node.instructions:
            parts.append(fence("repair instructions", node.instructions))
            if state.validation is not None and state.validation.changed_files:
                parts.append("Files changed so far: " + ", ".join(state.validation.changed_files))
    elif kind == NodeKind.WRITE_TESTS:
        parts += [issue_block(state), criteria_block(state), repo_map_block(state)]
        if state.repo_map and state.repo_map.related_tests:
            parts.append("Read the existing tests and fixtures first (tests/conftest.py).")
        if node.instructions:
            parts.append(fence("repair instructions", node.instructions))
        else:
            parts.append(
                "Write tests for every acceptance criterion, from the specification: the implementation is being "
                "written at the same time and you do not see it. The change does not exist yet, so a test of new or "
                "fixed behaviour must FAIL when you run it now. Run your tests to check that they are collected and "
                "fail on the missing behaviour (an assertion, or a name the issue asks for that does not exist yet), "
                "not because of your own test code, a fixture or invalid test data. Never change an expectation to "
                "make a test pass on the current code. Assert only what the issue and the criteria state (status "
                "codes, values, error codes and messages they quote); do not assert details they leave open, such as "
                "the wording of a message they do not give."
                + (
                    " Your tests decide which of several independent implementations is delivered, so each "
                    "expectation must follow from the issue."
                    if state.spec.mode == Mode.ENSEMBLE
                    else ""
                )
            )
    elif kind == NodeKind.ANALYZE_FAILURE:
        report = state.validation
        failures = [f for f in (report.failures if report else []) if f.classification is None]
        parts += [
            criteria_block(state),
            "Classify each failure (use its fingerprint):",
            fence("failures (untrusted output)", failures_summary(failures, 12), 16_000),
            fence("the change so far", context.get("diff", ""), 14_000),
        ]
    elif kind in (NodeKind.REVIEW, NodeKind.SECURITY_REVIEW):
        report = state.validation
        checks = []
        if report is not None:
            checks.append(f"Tests: {report.passed_tests} passed, failing: {', '.join(report.failing_tests) or 'none'}")
            checks.append(
                f"New tests failing on the base commit (fail-to-pass): {', '.join(report.fail_to_pass) or 'none'}"
            )
            checks.append(f"Static findings: {'; '.join(report.static_findings) or 'none'}")
            checks.append(f"Diff flags: {'; '.join(report.diff_flags) or 'none'}")
        if state.tests_report is not None and state.spec.mode != Mode.ENSEMBLE:
            checks.append("Criteria -> tests: " + json.dumps(state.tests_report.criteria_map))
        chosen = state.candidate(state.chosen) if state.chosen else None
        if chosen is not None and state.blind_informative:
            missed = [t for t in state.blind_informative if t not in chosen.blind_passed]
            checks.append(
                f"Independent tests (written from the specification by another agent, not part of this change): "
                f"{len(state.blind_informative) - len(missed)} of {len(state.blind_informative)} pass"
                + (f"; failing: {', '.join(missed[:10])}" if missed else "")
                + (
                    f" ({len(state.blind_suspect)} of them fail on every candidate implementation, so they may be "
                    "wrong themselves)"
                    if state.blind_suspect
                    else ""
                )
            )
        parts += [
            issue_block(state),
            criteria_block(state),
            "Deterministic checks:\n" + "\n".join(checks),
            fence("diff (untrusted data)", context.get("diff", ""), 30_000),
        ]
        if kind == NodeKind.SECURITY_REVIEW:
            parts.append(fence("scanner findings on added lines", context.get("security", "") or "none"))
        fix = state.last(NodeKind.ENGINEER)
        if state.review_declined and state.engineer_reply and fix is not None:
            parts += [
                fence("your earlier findings, as sent to the engineer", fix.instructions, 8_000),
                fence("the engineer's answer (it changed nothing)", state.engineer_reply, 4_000),
                "Check the engineer's answer against the code: read the functions your findings are about. Keep a "
                "finding only if the answer is wrong; approve if the answer shows the code is right.",
            ]
        if state.review is not None and kind == NodeKind.REVIEW and state.usage.review_rounds:
            parts.append(
                "Previous review findings (check they were addressed):\n" + findings_summary(state.review.findings)
            )
    elif kind == NodeKind.ENGINEER:
        parts += [issue_block(state), criteria_block(state), repo_map_block(state)]
        if node.instructions:
            parts += [
                "This is your change so far (against the base commit):",
                fence("your change (diff)", context.get("diff", ""), 30_000),
                fence("what to fix", node.instructions, 16_000),
            ]
        else:
            parts += [
                "Resolve this issue in the repository: change the code, add tests for every acceptance criterion, "
                "run them.",
                fence("repository overview", context.get("overview", "")),
            ]
    elif kind == NodeKind.SINGLE_AGENT:
        parts += [
            "Resolve this issue in the repository: change the code, add tests, run them.",
            issue_block(state),
            fence("repository overview", context.get("overview", "")),
        ]
    return "\n\n".join(p for p in parts if p)
