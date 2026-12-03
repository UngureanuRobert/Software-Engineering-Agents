"""The supervisor's deterministic core: ``decide`` what runs next and ``apply`` what came back.

Both functions are pure (state in, state/command out, time passed in), so they run unchanged inside a Temporal
workflow and are unit-tested without any infrastructure. LLM agents propose (intake, plan, review verdicts,
failure verdicts); this module disposes: it validates plans, routes failures by class, counts repairs, detects
failures that repeat, enforces budgets and decides when to stop.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from engineering_agents.analysis.pyindex import is_test_file
from engineering_agents.analysis.testedit import function_of
from engineering_agents.domain.models import (
    AGENT_FOR_NODE,
    Approval,
    Candidate,
    Delivery,
    Failure,
    FailureClass,
    ImplementationReport,
    Intake,
    Mode,
    Node,
    NodeKind,
    NodeResult,
    NodeStatus,
    Outcome,
    Plan,
    RepoMap,
    ReviewFinding,
    ReviewVerdict,
    TaskState,
    TestReportOut,
    ValidationReport,
)
from engineering_agents.engine.protocol import Signals
from engineering_agents.orchestrator import selection
from engineering_agents.orchestrator.clarify import recheck_note, settle_clarification, undecided_sentences
from engineering_agents.orchestrator.planning import fallback_plan, in_dependency_order, validate_plan

CODE_LIKE = {
    FailureClass.CODE,
    FailureClass.STATIC,
    FailureClass.TIMEOUT,
    FailureClass.TAMPERING,
    FailureClass.ENVIRONMENT,
}
TEST_LIKE = {FailureClass.TEST, FailureClass.WEAK_TESTS}
IGNORED = {FailureClass.PREEXISTING, FailureClass.FLAKY}
REPEAT_LIMIT = 2  # a fingerprint seen this many times after repairs means no progress


@dataclass
class RunNodes:
    nodes: list[Node]


@dataclass
class AwaitApproval:
    approvals: list[Approval]


@dataclass
class AwaitClarification:
    questions: list[str]


@dataclass
class Finish:
    outcome: Outcome
    reason: str


Command = RunNodes | AwaitApproval | AwaitClarification | Finish


@dataclass
class Event:
    type: str
    payload: dict[str, object] = field(default_factory=dict)


# ---- helpers -------------------------------------------------------------------------------------------------------


def _add(
    state: TaskState,
    kind: NodeKind,
    *,
    depends_on: list[str] | None = None,
    subtask: str | None = None,
    lane: str = "main",
    instructions: str = "",
    target: str = "",
) -> Node:
    node = Node(
        id=f"N{state.next_node}-{kind.value}",
        kind=kind,
        agent=AGENT_FOR_NODE[kind],
        depends_on=depends_on or [],
        subtask_id=subtask,
        lane=lane,
        instructions=instructions,
        target=target,
    )
    state.next_node += 1
    state.nodes.append(node)
    if kind in (NodeKind.IMPLEMENT, NodeKind.WRITE_TESTS, NodeKind.SINGLE_AGENT, NodeKind.ORACLE):
        state.round_nodes.append(node.id)
    return node


def _finish(state: TaskState, outcome: Outcome, reason: str) -> Finish:
    state.outcome = outcome
    state.outcome_reason = reason
    state.phase = "done"
    return Finish(outcome, reason)


def budget_exceeded(state: TaskState, now: datetime) -> str:
    limits = state.spec.budgets
    usage = state.usage
    if state.started_at and (now - state.started_at).total_seconds() > limits.wall_clock_s:
        return f"wall clock over {limits.wall_clock_s}s"
    if usage.llm_calls > limits.llm_calls:
        return f"{usage.llm_calls} LLM calls (limit {limits.llm_calls})"
    if usage.tokens > limits.tokens:
        return f"{usage.tokens} tokens (limit {limits.tokens})"
    if usage.tool_calls > limits.tool_calls:
        return f"{usage.tool_calls} tool calls (limit {limits.tool_calls})"
    if usage.sandbox_runs > limits.sandbox_runs:
        return f"{usage.sandbox_runs} sandbox runs (limit {limits.sandbox_runs})"
    return ""


def failures_summary(failures: list[Failure], limit: int = 8) -> str:
    lines = []
    for f in failures[:limit]:
        where = f"{f.file}:{f.line}" if f.file else f.stage
        cls = f.classification.value if f.classification else "unclassified"
        head = f"- [{cls}] fingerprint {f.fingerprint}: {f.nodeid or f.stage} at {where}"
        lines.append(f"{head}: {f.error_type} {f.message}".rstrip())
        if f.excerpt:
            lines.append("  " + f.excerpt[-700:].replace("\n", "\n  "))
    return "\n".join(lines)


def findings_summary(findings: list[ReviewFinding]) -> str:
    return "\n".join(f"- [{f.severity}/{f.category}] {f.file}:{f.line} {f.message}" for f in findings)


# ---- start ---------------------------------------------------------------------------------------------------------


def start(state: TaskState, now: datetime) -> TaskState:
    state.started_at = state.started_at or now
    state.status = "running"
    state.round_start_head = state.head
    mode = state.spec.mode
    _add(state, NodeKind.BASELINE)
    if mode in (Mode.GRAPH, Mode.LINEAR, Mode.ENSEMBLE):
        _add(state, NodeKind.INTAKE)
        state.phase = "intake"
    elif mode == Mode.SINGLE:
        _add(state, NodeKind.SINGLE_AGENT)
        state.phase = "single"
    elif mode == Mode.ORACLE:
        if state.spec.oracle_outcome != "needs_clarification":
            _add(state, NodeKind.ORACLE)
        state.phase = "oracle"
    else:
        state.phase = "noop"
    return state


# ---- decide --------------------------------------------------------------------------------------------------------


def decide(state: TaskState, now: datetime) -> Command:
    if state.outcome is not None:
        return Finish(state.outcome, state.outcome_reason)
    if state.cancel_requested:
        return _finish(state, Outcome.CANCELLED, "cancelled by an operator")
    over = budget_exceeded(state, now)
    if over:
        return _finish(state, Outcome.ESCALATED, f"budget exhausted: {over}")
    pending = [n for n in state.nodes if n.status == NodeStatus.PENDING]
    for node in pending:
        if any(state.node(d).status in (NodeStatus.FAILED, NodeStatus.SKIPPED) for d in node.depends_on):
            node.status = NodeStatus.SKIPPED
            node.error = "a dependency failed"
    ready = [
        n
        for n in pending
        if n.status == NodeStatus.PENDING and all(state.node(d).status == NodeStatus.SUCCEEDED for d in n.depends_on)
    ]
    if ready:
        return RunNodes(ready)
    return _advance(state, now)


def _advance(state: TaskState, now: datetime) -> Command:
    phase = state.phase
    mode = state.spec.mode
    baseline_node = state.last(NodeKind.BASELINE)
    if baseline_node is not None and baseline_node.status == NodeStatus.FAILED:
        return _finish(state, Outcome.FAILED, f"the base commit could not be checked: {baseline_node.error}")

    if phase == "noop":
        return _go(state, "deliver", NodeKind.DELIVER)
    if phase == "oracle":
        if state.spec.oracle_outcome == "needs_clarification":
            return _finish(state, Outcome.NEEDS_CLARIFICATION, "oracle: the task needs clarification")
        oracle = state.last(NodeKind.ORACLE)
        if oracle is None or oracle.status != NodeStatus.SUCCEEDED:
            return _finish(state, Outcome.FAILED, f"oracle patch did not apply: {oracle.error if oracle else ''}")
        return _go(state, "validate", NodeKind.VALIDATE)
    if phase == "single":
        node = state.last(NodeKind.SINGLE_AGENT)
        if node is None or node.status != NodeStatus.SUCCEEDED:
            return _finish(state, Outcome.ESCALATED, f"the engineer did not finish: {node.error if node else ''}")
        if state.intake is not None and state.intake.needs_clarification:
            return _finish(state, Outcome.NEEDS_CLARIFICATION, "; ".join(state.intake.questions) or "clarification")
        return _go(state, "validate", NodeKind.VALIDATE)

    if phase == "intake":
        intake_node = state.last(NodeKind.INTAKE)
        if intake_node is None or intake_node.status != NodeStatus.SUCCEEDED or state.intake is None:
            return _finish(state, Outcome.FAILED, f"intake failed: {intake_node.error if intake_node else ''}")
        if state.intake.needs_clarification:
            state.phase = "clarification"
            state.clarification_requested = True
            return AwaitClarification(state.intake.questions or state.intake.ambiguities or ["Please clarify."])
        undecided = undecided_sentences(f"{state.spec.title}\n{state.spec.issue}")
        if undecided and not state.intake_rechecked and not state.clarification_answers:
            # the issue says a decision is not taken yet and the intake asked nothing: one more look, pointed at it
            state.intake_rechecked = True
            return _go(state, "intake", NodeKind.INTAKE, instructions=recheck_note(undecided))
        return _go(state, "analyze", NodeKind.ANALYZE)
    if phase == "clarification":
        if len(state.clarification_answers) > state.clarification_round:
            state.clarification_round = len(state.clarification_answers)
            return _go(state, "intake", NodeKind.INTAKE)
        questions = state.intake.questions if state.intake else []
        return _finish(state, Outcome.NEEDS_CLARIFICATION, "; ".join(questions) or "the issue needs clarification")
    if phase == "analyze":
        if mode == Mode.ENSEMBLE:
            return _candidates_round(state)
        if mode == Mode.LINEAR:
            state.plan = fallback_plan(state.intake, state.repo_map, state.packages)
            return _build(state, state.plan)
        return _go(state, "plan", NodeKind.PLAN)
    if phase == "plan":
        return _after_plan(state)
    if phase == "candidates":
        return _after_candidates(state)
    if phase == "candidate_validation":
        return _after_candidate_validation(state)
    if phase == "cross_check":
        return _select(state)
    if phase == "dispute_check":
        return _settle_dispute(state)
    if phase == "fix_head":
        return _after_head_fix(state)
    if phase == "check_head":
        return _after_head_check(state)
    if phase == "build":
        round_nodes = [state.node(n) for n in state.round_nodes]
        if round_nodes and all(n.status != NodeStatus.SUCCEEDED for n in round_nodes):
            errors = "; ".join(f"{n.id}: {n.error[:200]}" for n in round_nodes)
            return _finish(state, Outcome.ESCALATED, f"every agent of the round failed ({errors})")
        return _go(state, "merge", NodeKind.MERGE)
    if phase == "merge":
        if state.merge_conflicts:
            conflicts = ", ".join(state.merge_conflicts)
            state.merge_conflicts = []
            state.usage.repairs += 1
            return _repair_round(
                state,
                code=f"Parallel changes conflicted in: {conflicts}. Re-apply the missing "
                f"part of the change on top of the current code.",
                tests="",
            )
        unchanged = _unchanged_after_failure(state)
        if unchanged is not None:
            return unchanged
        return _go(state, "validate", NodeKind.VALIDATE)
    if phase in ("validate", "triage"):
        report = state.validation
        if report is None:
            failed = state.last(NodeKind.VALIDATE)
            detail = f": {failed.error}" if failed is not None and failed.error else ""
            return _finish(state, Outcome.FAILED, f"validation produced no report{detail}")
        if mode in (Mode.SINGLE, Mode.ORACLE):
            if report.ok:
                return _approvals_or_full(state)
            detail = failures_summary(report.failures, 4)
            return _finish(state, Outcome.ESCALATED, f"validation failed:\n{detail}")
        if report.ok:
            if mode == Mode.LINEAR and state.review is not None:
                return _approvals_or_full(state)
            return _review(state)
        return _route_failures(state, report)
    if phase == "set_aside":
        node = state.last(NodeKind.SET_ASIDE_TESTS)
        if node is not None and node.status == NodeStatus.SUCCEEDED:
            return _go(state, "validate", NodeKind.VALIDATE)
        # the test could not be taken out (a collection error has no function to remove, a module that does not
        # parse): the failure goes through the usual routing instead, and this test is not tried again
        if state.validation is not None and not state.validation.ok:
            return _route_failures(state, state.validation)
        return _finish(
            state, Outcome.ESCALATED, f"the disputed test could not be set aside: {node.error if node else ''}"
        )
    if phase == "review":
        return _after_review_ensemble(state) if mode == Mode.ENSEMBLE else _after_review(state)
    if phase == "approval":
        pending = [a for a in state.approvals if a.status == "pending"]
        if pending:
            return AwaitApproval(pending)
        rejected = [a for a in state.approvals if a.status == "rejected"]
        if rejected:
            reasons = "; ".join(f"{a.kind}: {a.reason or 'rejected'}" for a in rejected)
            return _finish(state, Outcome.REJECTED, f"approval rejected ({reasons})")
        expired = [a for a in state.approvals if a.status == "expired"]
        if expired:
            return _finish(state, Outcome.ESCALATED, "approval request expired")
        return _go(state, "full", NodeKind.FULL_VALIDATION)
    if phase == "full":
        report = state.full_validation
        if report is not None and report.ok:
            return _go(state, "deliver", NodeKind.DELIVER)
        if mode == Mode.ENSEMBLE and report is not None:
            failures = [f for f in report.failures if f.classification not in IGNORED] or report.failures
            return _repair_chosen(
                state,
                "full",
                "Validation in a clean environment failed. Fix it at the cause:\n" + failures_summary(failures),
                "the clean-environment validation still fails",
            )
        if mode in (Mode.SINGLE, Mode.ORACLE) or report is None:
            failed = state.last(NodeKind.FULL_VALIDATION)
            detail = failures_summary(report.failures, 3) if report else f"no report: {failed.error if failed else ''}"
            return _finish(state, Outcome.ESCALATED, f"full validation failed:\n{detail}")
        state.validation = report  # triage and the repair round must see the failures of this report
        return _route_failures(state, report)
    if phase == "deliver":
        node = state.last(NodeKind.DELIVER)
        if node is not None and node.status == NodeStatus.SUCCEEDED:
            return _finish(state, Outcome.DELIVERED, "pull request draft prepared")
        return _finish(state, Outcome.FAILED, f"delivery failed: {node.error if node else ''}")
    return _finish(state, Outcome.FAILED, f"unknown phase {phase!r}")


def _go(state: TaskState, phase: str, kind: NodeKind, **kwargs: object) -> RunNodes:
    state.phase = phase
    node = _add(state, kind, **kwargs)  # type: ignore[arg-type]
    return RunNodes([node])


def _after_plan(state: TaskState) -> Command:
    node = state.last(NodeKind.PLAN)
    plan = state.plan
    errors: list[str] = []
    if node is None or node.status != NodeStatus.SUCCEEDED or plan is None:
        errors = [f"the planner did not produce a plan: {node.error if node else ''}"]
    else:
        plan, errors = validate_plan(plan, state.intake, state.repo_files)
    if errors:
        state.plan_errors = errors
        if state.plan_attempts < 2:
            return _go(
                state,
                "plan",
                NodeKind.PLAN,
                instructions="Your previous plan was rejected:\n- "
                + "\n- ".join(errors)
                + "\nSubmit a corrected plan.",
            )
        plan = fallback_plan(state.intake, state.repo_map, state.packages)
    state.plan = plan
    state.plan_errors = []
    return _build(state, plan)  # type: ignore[arg-type]


def _build(state: TaskState, plan: Plan) -> RunNodes:
    state.phase = "build"
    state.round_start_head = state.head
    state.round_nodes = []
    created: dict[str, Node] = {}
    implement = in_dependency_order([s for s in plan.subtasks if s.kind == "implement"])
    parallel = len(implement) > 1
    linear = state.spec.mode == Mode.LINEAR
    for sub in implement:
        known = [d for d in sub.depends_on if d in created]  # a dependency on the tests subtask has no build order
        deps = [created[d].id for d in known]
        lane = created[known[0]].lane if known else (sub.id if parallel else "main")
        created[sub.id] = _add(state, NodeKind.IMPLEMENT, depends_on=deps, subtask=sub.id, lane=lane)
    for sub in [s for s in plan.subtasks if s.kind == "tests"]:
        deps = [n.id for n in created.values()] if linear else []
        created[sub.id] = _add(
            state, NodeKind.WRITE_TESTS, depends_on=deps, subtask=sub.id, lane="main" if linear else "tests"
        )
    nodes = [n for n in created.values() if not n.depends_on]
    return RunNodes(nodes)


def _repair_round(state: TaskState, *, code: str, tests: str) -> RunNodes:
    state.phase = "build"
    state.round_start_head = state.head
    state.round_nodes = []
    nodes = []
    if code:
        nodes.append(_add(state, NodeKind.IMPLEMENT, lane="repair-code", instructions=code))
    if tests:
        nodes.append(_add(state, NodeKind.WRITE_TESTS, lane="repair-tests", instructions=tests))
    return RunNodes(nodes)


SET_ASIDE_LIMIT = 2  # tests per task


def _disputed_test(state: TaskState, report: ValidationReport, *, times: int) -> str | None:
    """The one test of the team's own that keeps failing while everything else passes, if that is the whole problem.

    On the development run with a 30B model, 7 of the 9 escalated tasks had code that passed every hidden test; what
    failed validation were tests the Test Engineering agent wrote with a wrong expectation (an error message, a
    rounding, a mock), which the repairs never fixed. Simulated on every failed validation of that run: taking out
    a single new test that failed again after a repair round would have resolved four more tasks and delivered no
    wrong code; at two failing tests the code was wrong as often as right, so only one is set aside. Never a test
    file of the base commit, never more than SET_ASIDE_LIMIT per task, and validation runs again afterwards (it still
    requires a new test that fails on the base)."""
    if state.spec.mode not in (Mode.GRAPH, Mode.LINEAR) or len(state.set_aside_tests) >= SET_ASIDE_LIMIT:
        return None
    blocking = [f for f in report.failures if f.classification not in IGNORED]
    if not blocking or any(f.stage not in ("targeted", "suite") or not f.nodeid for f in blocking):
        return None
    tests = {function_of(f.nodeid) for f in blocking}
    if len(tests) != 1:
        return None
    test = tests.pop()
    path = test.split("::", 1)[0]
    if path in state.repo_files or not is_test_file(path) or state.test_failures.get(test, 0) < times:
        return None
    return None if test in state.set_aside_failed else test


def _set_aside(state: TaskState, test: str) -> RunNodes:
    return _go(state, "set_aside", NodeKind.SET_ASIDE_TESTS, instructions=test)


def _last_index(state: TaskState, kind: NodeKind) -> int:
    return max((i for i, n in enumerate(state.nodes) if n.kind == kind), default=-1)


def _unchanged_after_failure(state: TaskState) -> Command | None:
    """A round after a failed validation that changed nothing: validating the same tree again only repeats its
    failures. After a repair round the plan is revised at once (the repairs are not converging); after a revised plan
    that changed nothing too, the task stops. On the development run with a 30B model, tasks went on for up to 40
    minutes after such a round, revalidating the same tree and replanning, and none of them was resolved."""
    report = state.validation
    if report is None or report.ok or state.head != report.tree:
        return None
    disputed = _disputed_test(state, report, times=1)  # the repair round left it failing: it changed nothing
    if disputed:
        return _set_aside(state, disputed)
    failures = [f for f in report.failures if f.classification not in IGNORED] or report.failures
    summary = failures_summary(failures, 3)
    if state.spec.mode == Mode.LINEAR:
        return _finish(state, Outcome.ESCALATED, "linear pipeline: its repair pass changed nothing\n" + summary)
    after_plan = _last_index(state, NodeKind.PLAN) > max(
        _last_index(state, NodeKind.VALIDATE), _last_index(state, NodeKind.FULL_VALIDATION)
    )
    if after_plan or state.usage.plan_revisions >= state.spec.budgets.plan_revisions:
        what = "the revised plan" if after_plan else "the repair round"
        return _finish(
            state, Outcome.ESCALATED, f"no progress: {what} changed nothing and the same failures remain\n" + summary
        )
    state.usage.plan_revisions += 1
    state.plan_attempts = 0
    return _go(
        state,
        "plan",
        NodeKind.PLAN,
        instructions=(
            "The last repair round changed nothing and validation still fails. Revise the plan (scope, approach) "
            "using this evidence:\n" + summary
        ),
    )


def _route_failures(state: TaskState, report: ValidationReport) -> Command:
    mode = state.spec.mode
    failures = [f for f in report.failures if f.classification not in IGNORED]
    if not failures:
        return _finish(state, Outcome.ESCALATED, "validation failed without an actionable failure")
    limits = state.spec.budgets
    disputed = _disputed_test(state, report, times=2)  # failed again after a repair round
    if disputed:
        return _set_aside(state, disputed)
    if mode == Mode.LINEAR:
        if state.usage.repairs >= 1:
            return _finish(state, Outcome.ESCALATED, "linear pipeline: still failing after its repair pass")
        state.usage.repairs += 1
        return _repair_round(state, code="Validation failed. Fix it:\n" + failures_summary(failures), tests="")
    unclassified = [f for f in failures if f.classification is None]
    if unclassified and state.triage_done_for != report.tree:
        state.triage_done_for = report.tree
        return _go(state, "triage", NodeKind.ANALYZE_FAILURE)
    for f in unclassified:  # triage could not decide: the implementation is the usual culprit
        f.classification = FailureClass.CODE
        f.reason = f.reason or "unresolved assertion in a new test"
    if any(f.classification == FailureClass.SPEC for f in failures):
        conflict = next(f for f in failures if f.classification == FailureClass.SPEC)
        return _finish(state, Outcome.ESCALATED, f"the acceptance criteria conflict: {conflict.reason}")
    repeated = [f for f in failures if state.failure_history.get(f.fingerprint, 0) > REPEAT_LIMIT]
    if repeated:
        if state.usage.plan_revisions < limits.plan_revisions:
            state.usage.plan_revisions += 1
            state.plan_attempts = 0
            return _go(
                state,
                "plan",
                NodeKind.PLAN,
                instructions=(
                    "The previous plan did not converge: the same failures came back after repairs. Revise the plan "
                    "(scope, approach) using this evidence:\n" + failures_summary(repeated)
                ),
            )
        return _finish(
            state,
            Outcome.ESCALATED,
            "no progress: the same failures keep coming back\n" + failures_summary(repeated, 3),
        )
    if state.usage.repairs >= limits.repairs:
        return _finish(
            state, Outcome.ESCALATED, f"repair budget exhausted ({limits.repairs})\n" + failures_summary(failures, 3)
        )

    def in_tests(f: Failure) -> bool:
        return f.classification == FailureClass.STATIC and is_test_file(f.file)

    code = [f for f in failures if f.classification in CODE_LIKE and not in_tests(f)]
    tests = [f for f in failures if f.classification in TEST_LIKE or in_tests(f)]
    state.usage.repairs += 1
    return _repair_round(
        state,
        code=("Validation found defects in the implementation. Fix them at their cause:\n" + failures_summary(code))
        if code
        else "",
        tests=(
            "Validation found problems with the tests. Fix the tests (do not weaken what they check):\n"
            + failures_summary(tests)
        )
        if tests
        else "",
    )


def _needs_security_review(state: TaskState) -> bool:
    if state.intake is not None and "security_sensitive" in state.intake.risks:
        return True
    report = state.validation
    return bool(report and any(flag.startswith("sensitive:") for flag in report.diff_flags))


def _review(state: TaskState) -> RunNodes:
    state.phase = "review"
    state.review = None
    state.security = None
    nodes = [_add(state, NodeKind.REVIEW)]
    if state.spec.mode in (Mode.GRAPH, Mode.ENSEMBLE) and _needs_security_review(state):
        nodes.append(_add(state, NodeKind.SECURITY_REVIEW))
    return RunNodes(nodes)


def _after_review(state: TaskState) -> Command:
    review, security = state.review, state.security
    review_node = state.last(NodeKind.REVIEW)
    if review is None:
        return _finish(state, Outcome.ESCALATED, f"review failed: {review_node.error if review_node else ''}")
    security_node = state.last(NodeKind.SECURITY_REVIEW)
    if security is None and security_node is not None and security_node.status == NodeStatus.FAILED:
        # a security review that was needed and gave no verdict must not count as a pass
        return _finish(state, Outcome.ESCALATED, f"security review failed: {security_node.error}")
    limits = state.spec.budgets
    verdicts = [review] + ([security] if security else [])
    if all(v.verdict == "approve" for v in verdicts):
        return _approvals_or_full(state)
    if state.spec.mode == Mode.LINEAR:
        if state.usage.review_rounds >= 1:
            return _approvals_or_full(state)
        state.usage.review_rounds += 1
        findings = [f for v in verdicts for f in v.findings]
        return _repair_round(state, code="The reviewer asked for changes:\n" + findings_summary(findings), tests="")
    if any(v.verdict == "reject" for v in verdicts):
        if state.usage.plan_revisions < limits.plan_revisions:
            state.usage.plan_revisions += 1
            state.plan_attempts = 0
            reasons = "; ".join(v.summary for v in verdicts if v.verdict == "reject")
            return _go(
                state,
                "plan",
                NodeKind.PLAN,
                instructions=f"The reviewer rejected the approach: {reasons}\nPlan a different approach.",
            )
        return _finish(state, Outcome.ESCALATED, "the reviewer rejected the change and the plan budget is used up")
    if state.usage.review_rounds >= limits.review_rounds:
        return _finish(state, Outcome.ESCALATED, f"review still requests changes after {limits.review_rounds} rounds")
    state.usage.review_rounds += 1
    findings = [f for v in verdicts for f in v.findings if f.severity in ("blocker", "major", "minor")]
    code = [f for f in findings if f.route_to != "tests"]
    tests = [f for f in findings if f.route_to == "tests"]
    if not code and not tests:
        return _approvals_or_full(state)
    return _repair_round(
        state,
        code=("The reviewers asked for these changes:\n" + findings_summary(code)) if code else "",
        tests=("The reviewers asked for these test changes:\n" + findings_summary(tests)) if tests else "",
    )


# ---- ensemble mode -------------------------------------------------------------------------------------------------

CANDIDATE_REPAIRS = 2  # repair rounds per candidate while none of them is valid
REPAIR_WIDTH = 2  # candidates repaired at the same time (the most promising ones)
HEAD_FIXES = 2  # repairs of the chosen change (review findings, clean-environment failures) before the next candidate


def _candidates_round(state: TaskState) -> RunNodes:
    """Every engineer resolves the issue on its own, from the base commit; the Test Engineering agent writes tests from
    the specification at the same time, without seeing any implementation (orchestrator/selection.py)."""
    state.phase = "candidates"
    nodes = []
    for i in range(1, state.spec.candidates + 1):
        lane = f"candidate-{i}"
        temperature = None if i == 1 else state.spec.sample_temperature
        state.candidates.append(Candidate(lane=lane, temperature=temperature))
        nodes.append(_add(state, NodeKind.ENGINEER, lane=lane, target=state.base_sha))
    nodes.append(_add(state, NodeKind.WRITE_TESTS, lane="tests", target=state.base_sha))
    return RunNodes(nodes)


def _after_candidates(state: TaskState) -> Command:
    todo = [c for c in state.candidates if c.tree and (c.validation is None or c.validation.tree != c.tree)]
    if todo:
        state.phase = "candidate_validation"
        return RunNodes([_add(state, NodeKind.VALIDATE, lane=c.lane, target=c.tree) for c in todo])
    return _after_candidate_validation(state)


def _after_candidate_validation(state: TaskState) -> Command:
    if selection.valid_candidates(state):
        if state.blind_tree and state.blind_tree != state.base_sha:
            return _go(state, "cross_check", NodeKind.CROSS_CHECK)
        return _select(state)
    order = {c.lane: i for i, c in enumerate(state.candidates)}
    repairable = [c for c in state.candidates if c.tree and c.validation is not None and c.repairs < CANDIDATE_REPAIRS]
    repairable.sort(key=lambda c: (selection.blocking_count(c), order[c.lane]))
    if not repairable:
        tried = [c for c in state.candidates if c.validation is not None]
        if not tried:
            notes = "; ".join(f"{c.lane}: {c.note}" for c in state.candidates if c.note)
            return _finish(state, Outcome.ESCALATED, f"no engineer produced a change ({notes or 'no edits'})")
        best = min(tried, key=lambda c: (selection.blocking_count(c), order[c.lane]))
        detail = failures_summary(best.validation.failures, 3) if best.validation else ""
        return _finish(state, Outcome.ESCALATED, f"no candidate change passed validation (best: {best.lane})\n{detail}")
    state.phase = "candidates"
    state.usage.repairs += 1
    nodes = []
    for c in repairable[:REPAIR_WIDTH]:
        c.repairs += 1
        report = c.validation
        assert report is not None
        failures = [f for f in report.failures if f.classification not in IGNORED] or report.failures
        nodes.append(
            _add(
                state,
                NodeKind.ENGINEER,
                lane=c.lane,
                target=c.tree,
                instructions="Validation of your change failed. Fix it at the cause:\n" + failures_summary(failures),
            )
        )
    return RunNodes(nodes)


def _adopt(state: TaskState, candidate: Candidate) -> None:
    state.chosen = candidate.lane
    state.head = candidate.tree
    state.validation = candidate.validation
    state.lanes = {}
    state.review = None
    state.security = None
    state.head_fixes = 0
    state.fallback_tree = ""
    state.fallback_validation = None
    state.review_declined = False
    state.engineer_reply = ""
    state.disputed_findings = []


def _select(state: TaskState) -> Command:
    ranked = selection.ranking(state)
    if not ranked:
        return _finish(state, Outcome.ESCALATED, "no valid candidate change is left")
    valid = [c for c, _ in ranked]
    state.blind_suspect = sorted(set(state.blind_informative) - set(selection.credible_tests(state, valid)))
    chosen = ranked[0][0]
    _adopt(state, chosen)
    missed = selection.missed_credible(state, chosen)
    if missed and not state.blind_repair_done:
        # another independent implementation passes tests this one fails: the engineer reads them against the issue
        state.blind_repair_done = True
        state.fallback_tree, state.fallback_validation = chosen.tree, chosen.validation
        lines = []
        for test in missed[:8]:
            message = chosen.blind_messages.get(test, "")
            lines.append(f"- {test}: {message}" if message else f"- {test}")
        return _fix_head(
            state,
            "blind",
            "These tests were written from the specification by another engineer, who did not see your code. They "
            "fail on your change, while another independent implementation passes them:\n"
            + "\n".join(lines)
            + "\nRead each test against the issue and the acceptance criteria. Where it expects what the criteria "
            "require, your code is wrong: fix it. Where it asserts something the criteria do not require, leave your "
            "code as it is. These tests are not in your workspace; do not copy them.",
        )
    return _review(state)


def _fix_head(state: TaskState, why: str, instructions: str) -> RunNodes:
    state.head_fix = why
    if why != "blind":
        state.head_fixes += 1
    return _go(state, "fix_head", NodeKind.ENGINEER, lane=state.chosen, target=state.head, instructions=instructions)


def _after_head_fix(state: TaskState) -> Command:
    node = state.last(NodeKind.ENGINEER)
    unchanged = node is None or node.status != NodeStatus.SUCCEEDED or node.tree_out == node.tree_in
    report = state.validation
    declined = (
        unchanged
        and node is not None
        and node.status == NodeStatus.SUCCEEDED
        and state.head_fix == "review"
        and not state.review_declined
        and report is not None
        and report.ok
        and report.tree == state.head
    )
    if declined:
        # the engineer disagrees with the reviewers and changed nothing: they read its answer before anything else
        # happens (first fresh held-out run: both reviewers called a correct restock a logic error, without reading
        # the function it calls; the engineer explained it, and the candidate was dropped)
        assert node is not None
        state.review_declined = True
        state.engineer_reply = node.summary
        return _review(state)
    if unchanged:
        error = f": {node.error}" if node is not None and node.error else ""
        return _head_fix_failed(state, f"the engineer changed nothing{error}")
    state.review_declined = False
    state.engineer_reply = ""
    return _go(state, "check_head", NodeKind.VALIDATE)


def _after_head_check(state: TaskState) -> Command:
    report = state.validation
    if report is not None and report.ok and report.tree == state.head:
        candidate = state.candidate(state.chosen)
        if candidate is not None:
            candidate.validation = report
        state.fallback_tree, state.fallback_validation = "", None
        return _review(state)
    detail = failures_summary(report.failures, 3) if report else "validation produced no report"
    return _head_fix_failed(state, detail)


def _head_fix_failed(state: TaskState, detail: str) -> Command:
    candidate = state.candidate(state.chosen)
    if state.head_fix == "blind" and state.fallback_tree:
        # the repair did not give a valid change: keep the change as it was before the independent tests were read
        state.head = state.fallback_tree
        state.validation = state.fallback_validation
        if candidate is not None:
            candidate.tree = state.fallback_tree
            candidate.validation = state.fallback_validation
        state.fallback_tree, state.fallback_validation = "", None
        return _review(state)
    report = state.validation
    if report is not None and not report.ok and report.tree == state.head and state.head_fixes < HEAD_FIXES:
        failures = [f for f in report.failures if f.classification not in IGNORED] or report.failures
        return _fix_head(
            state,
            state.head_fix,
            "Validation of your change failed. Fix it at the cause:\n" + failures_summary(failures),
        )
    return _next_candidate(state, f"its repair ({state.head_fix}) failed: {detail}")


def _repair_chosen(state: TaskState, why: str, instructions: str, exhausted: str) -> Command:
    if state.head_fixes >= HEAD_FIXES:
        return _next_candidate(state, exhausted)
    return _fix_head(state, why, instructions)


def _next_candidate(state: TaskState, reason: str) -> Command:
    """The chosen change cannot be delivered: the next valid candidate, if any, is reviewed instead."""
    state.rejected_candidates.append(state.chosen)
    ranked = selection.ranking(state)
    if not ranked:
        return _finish(state, Outcome.ESCALATED, f"{state.chosen}: {reason}; no other valid candidate")
    _adopt(state, ranked[0][0])
    return _review(state)


REVIEW_ATTEMPTS = 2  # reviews of one change that may end without a verdict before the task stops


def _disputed_review(state: TaskState, findings: list[ReviewFinding]) -> Command:
    """The engineer declined the reviewers' findings and the reviewers, having read its answer, keep them. The
    independent tests settle it: if the change passes every credible one (fresh results for the current tree), it goes
    on as a draft with the findings marked as disputed for the maintainer; otherwise the next candidate is tried."""
    state.disputed_findings = [f"[{f.severity}/{f.category}] {f.file}:{f.line} {f.message}" for f in findings]
    chosen = state.candidate(state.chosen)
    stale = chosen is not None and chosen.checked_tree != chosen.tree
    if stale and state.blind_tree and state.blind_tree != state.base_sha:
        return _go(state, "dispute_check", NodeKind.CROSS_CHECK)
    return _settle_dispute(state)


def _settle_dispute(state: TaskState) -> Command:
    chosen = state.candidate(state.chosen)
    credible = selection.credible_tests(state, selection.valid_candidates(state))
    if chosen is not None and credible and not selection.missed_credible(state, chosen):
        return _approvals_or_full(state)
    state.disputed_findings = []
    return _next_candidate(state, "the engineer and the reviewers disagree and the independent tests do not settle it")


def _after_review_ensemble(state: TaskState) -> Command:
    review, security = state.review, state.security
    review_node = state.last(NodeKind.REVIEW)
    if review is None:
        # a reviewer that ends without a verdict (a local check with a 3B model) gets one more try on the same change
        failed = [
            n for n in state.nodes_of(NodeKind.REVIEW) if n.tree_in == state.head and n.status == NodeStatus.FAILED
        ]
        if len(failed) < REVIEW_ATTEMPTS:
            return _review(state)
        return _finish(state, Outcome.ESCALATED, f"review failed: {review_node.error if review_node else ''}")
    security_node = state.last(NodeKind.SECURITY_REVIEW)
    if security is None and security_node is not None and security_node.status == NodeStatus.FAILED:
        return _finish(state, Outcome.ESCALATED, f"security review failed: {security_node.error}")
    verdicts = [review] + ([security] if security else [])
    if all(v.verdict == "approve" for v in verdicts):
        state.review_declined = False
        return _approvals_or_full(state)
    if any(v.verdict == "reject" for v in verdicts):
        reasons = "; ".join(v.summary for v in verdicts if v.verdict == "reject")
        return _next_candidate(state, f"the reviewer rejected it: {reasons}")
    state.usage.review_rounds += 1
    findings = [f for v in verdicts for f in v.findings if f.severity in ("blocker", "major", "minor")]
    if not findings:
        return _approvals_or_full(state)
    if state.review_declined:
        return _disputed_review(state, findings)
    return _repair_chosen(
        state,
        "review",
        "The reviewers asked for these changes:\n"
        + findings_summary(findings)
        + "\nMake them, keep what already works, and update your tests where the change needs it.",
        "the reviewers still ask for changes",
    )


def _approvals_or_full(state: TaskState) -> Command:
    report = state.validation
    needed = report.approvals_needed if report else []
    digests = report.approval_digests if report else {}
    for kind in needed:
        digest = digests.get(kind, "")
        latest = next((a for a in reversed(state.approvals) if a.kind == kind), None)
        # an approval covers the content a person saw: a later repair that changes it needs a new decision
        if latest is None or (latest.status == "approved" and latest.digest != digest):
            state.approvals.append(
                Approval(
                    id=f"A{len(state.approvals) + 1}-{kind}",
                    kind=kind,  # type: ignore[arg-type]
                    subject=", ".join(f for f in (report.changed_files if report else []) if _relevant(kind, f))
                    or kind,
                    details=f"The change includes a {kind.replace('_', ' ')}; a maintainer approves it first.",
                    digest=digest,
                )
            )
    if any(a.status == "pending" for a in state.approvals):
        state.phase = "approval"
        return AwaitApproval([a for a in state.approvals if a.status == "pending"])
    state.phase = "approval"
    return _advance(state, datetime.min)


def _relevant(kind: str, path: str) -> bool:
    if kind == "schema_migration":
        return "migrations" in path or "alembic" in path
    if kind == "dependency_change":
        return "requirements" in path or path.endswith(("pyproject.toml", "setup.py", "setup.cfg"))
    return True


# ---- apply ---------------------------------------------------------------------------------------------------------


def mark_running(state: TaskState, nodes: list[Node], now: datetime) -> None:
    for node in nodes:
        node.status = NodeStatus.RUNNING
        node.started_at = now
        node.tree_in = node.target or (
            state.lanes.get(node.lane, state.head)
            if node.kind in (NodeKind.IMPLEMENT, NodeKind.WRITE_TESTS)
            else state.head
        )
        if node.depends_on:
            previous = state.node(node.depends_on[-1])
            if previous.tree_out and previous.lane == node.lane:
                node.tree_in = previous.tree_out


def apply(state: TaskState, result: NodeResult, now: datetime) -> list[Event]:
    node = state.node(result.node_id)
    node.status = NodeStatus.SUCCEEDED if result.ok else NodeStatus.FAILED
    node.summary = result.summary[:2000]
    node.error = result.error[:2000]
    node.finished_at = result.finished_at or now
    node.tree_out = result.tree_out or node.tree_in
    node.llm_calls = result.usage.llm_calls
    node.tool_calls = result.usage.tool_calls
    state.usage = state.usage.add(result.usage)
    events: list[Event] = []
    out = result.output
    kind = node.kind
    if kind == NodeKind.BASELINE and "report" in out:
        state.baseline = ValidationReport.model_validate(out["report"])
    elif kind == NodeKind.INTAKE:
        state.intake_attempts += 1
        if result.ok and out.get("intake"):
            requester_text = "\n".join([state.spec.title, state.spec.issue, *state.clarification_answers])
            state.intake, not_asked = settle_clarification(Intake.model_validate(out["intake"]), requester_text)
            if not_asked:
                events.append(Event("clarification_not_asked", {"questions": not_asked}))
    elif kind == NodeKind.ANALYZE:
        if out.get("repo_map"):
            state.repo_map = RepoMap.model_validate(out["repo_map"])
        state.repo_files = list(out.get("repo_files", state.repo_files))
        state.packages = list(out.get("packages", state.packages))
    elif kind == NodeKind.PLAN:
        state.plan_attempts += 1
        if result.ok and out.get("plan"):
            plan = Plan.model_validate(out["plan"])
            plan.version = (state.plan.version + 1) if state.plan else 1
            state.plan = plan
            events.append(Event("plan_created", {"version": plan.version, "subtasks": len(plan.subtasks)}))
    elif kind in (NodeKind.IMPLEMENT, NodeKind.WRITE_TESTS, NodeKind.SINGLE_AGENT, NodeKind.ORACLE):
        if result.ok:
            state.lanes[node.lane] = node.tree_out
        if out.get("fault_injected"):
            state.fault_injected = True
            events.append(Event("fault_injected", {"node": node.id, "detail": out.get("fault_detail", "")}))
        if kind == NodeKind.WRITE_TESTS and out.get("tests_report"):
            state.tests_report = TestReportOut.model_validate(out["tests_report"])
        if kind == NodeKind.WRITE_TESTS and state.spec.mode == Mode.ENSEMBLE and result.ok:
            state.blind_tree = node.tree_out
        if kind == NodeKind.SINGLE_AGENT and out.get("engineer"):
            report = out["engineer"]
            if report.get("needs_clarification"):
                state.intake = Intake(
                    summary=report.get("summary", ""),
                    needs_clarification=True,
                    questions=list(report.get("questions", [])),
                )
        if kind == NodeKind.ORACLE and result.ok:
            state.head = node.tree_out
        if kind == NodeKind.SINGLE_AGENT and result.ok:
            state.head = node.tree_out
        if kind == NodeKind.IMPLEMENT and out.get("implementation"):
            ImplementationReport.model_validate(out["implementation"])
    elif kind == NodeKind.MERGE:
        if result.ok:
            state.head = result.tree_out or state.head
            state.lanes = {}
            state.merge_conflicts = []
        else:
            state.merge_conflicts = list(out.get("conflicts", [])) or ["(unknown)"]
            state.head = out.get("partial_head", state.head)
            state.lanes = {}
    elif kind == NodeKind.ENGINEER:
        candidate = state.candidate(node.lane)
        if candidate is not None:
            candidate.nodes.append(node.id)
            if result.ok and node.tree_out and node.tree_out != node.tree_in:
                candidate.tree = node.tree_out
            elif not result.ok and not candidate.tree:
                candidate.note = result.error[:300]
            if state.chosen == node.lane and candidate.tree:
                state.head = candidate.tree
    elif kind == NodeKind.VALIDATE and node.lane.startswith("candidate-") and state.candidate(node.lane) is not None:
        candidate = state.candidate(node.lane)
        assert candidate is not None
        if out.get("report"):
            candidate.validation = ValidationReport.model_validate(out["report"])
        else:  # no report: the candidate counts as failing, so it is not validated again and again
            candidate.validation = ValidationReport(
                tree=node.target,
                kind="fast",
                ok=False,
                failures=[Failure(fingerprint="no-report", stage="validate", message=result.error[:500])],
            )
        checked = candidate.validation
        events.append(
            Event(
                "validation",
                {
                    "kind": checked.kind,
                    "ok": checked.ok,
                    "tree": checked.tree,
                    "lane": node.lane,
                    "failing": checked.failing_tests[:20],
                },
            )
        )
    elif kind == NodeKind.CROSS_CHECK:
        if result.ok:
            state.blind_informative = list(out.get("informative", []))
            for lane, res in dict(out.get("candidates", {})).items():
                candidate = state.candidate(lane)
                if candidate is not None:
                    candidate.blind_passed = list(res.get("passed", []))
                    candidate.blind_failed = list(res.get("failed", []))
                    candidate.blind_messages = dict(res.get("messages", {}))
                    candidate.checked_tree = candidate.tree
        events.append(
            Event(
                "candidates_ranked",
                {
                    "independent_tests": len(state.blind_informative),
                    "ranking": [{"lane": c.lane, "credible_passed": n} for c, n in selection.ranking(state)],
                },
            )
        )
    elif kind in (NodeKind.VALIDATE, NodeKind.FULL_VALIDATION) and out.get("report"):
        report = ValidationReport.model_validate(out["report"])
        # count validation rounds, not occurrences: the same rule broken on three lines of one file shares a
        # fingerprint (line numbers are normalised) and must not look like a failure that survived three repairs
        for fp in {f.fingerprint for f in report.failures if f.classification not in IGNORED}:
            state.failure_history[fp] = state.failure_history.get(fp, 0) + 1
        for test in {function_of(f.nodeid) for f in report.failures if f.nodeid and f.classification not in IGNORED}:
            state.test_failures[test] = state.test_failures.get(test, 0) + 1
        if kind == NodeKind.VALIDATE:
            state.validation = report
        else:
            state.full_validation = report
        events.append(
            Event(
                "validation",
                {"kind": report.kind, "ok": report.ok, "tree": report.tree, "failing": report.failing_tests[:20]},
            )
        )
    elif kind == NodeKind.VALIDATE:  # no report for this tree: the previous tree's verdict must not stand in for it
        state.validation = None
    elif kind == NodeKind.SET_ASIDE_TESTS:
        if result.ok:
            state.head = node.tree_out
            state.set_aside_tests += [str(t) for t in out.get("set_aside", [])]
            events.append(Event("tests_set_aside", {"tests": list(out.get("set_aside", []))}))
        else:
            state.set_aside_failed += [line for line in node.instructions.splitlines() if line.strip()]
    elif kind == NodeKind.FULL_VALIDATION:
        state.full_validation = None
    elif kind == NodeKind.ANALYZE_FAILURE and state.validation is not None:
        verdicts = {v["fingerprint"]: v for v in out.get("verdicts", [])}
        for failure in state.validation.failures:
            verdict = verdicts.get(failure.fingerprint)
            if verdict and failure.classification is None:
                failure.classification = FailureClass(verdict["classification"])
                failure.reason = verdict.get("reason", "")
    elif kind == NodeKind.REVIEW and out.get("verdict"):
        state.review = ReviewVerdict.model_validate(out["verdict"])
        events.append(Event("review", {"verdict": state.review.verdict, "findings": len(state.review.findings)}))
    elif kind == NodeKind.SECURITY_REVIEW and out.get("verdict"):
        state.security = ReviewVerdict.model_validate(out["verdict"])
        events.append(Event("security_review", {"verdict": state.security.verdict}))
    elif kind == NodeKind.DELIVER and out.get("delivery"):
        state.delivery = Delivery.model_validate(out["delivery"])
    return events


def apply_signals(state: TaskState, signals: Signals, now: datetime) -> list[Event]:
    events: list[Event] = []
    if signals.cancel and not state.cancel_requested:
        state.cancel_requested = True
        events.append(Event("cancel_requested"))
    for approval in state.approvals:
        decision = signals.approvals.get(approval.id)
        if decision and approval.status == "pending":
            status, by, reason = decision
            approval.status = "approved" if status == "approve" else "rejected"
            approval.decided_by = by
            approval.reason = reason
            approval.decided_at = now
            events.append(Event("approval_decided", {"id": approval.id, "status": approval.status, "by": by}))
    if len(signals.answers) > len(state.clarification_answers):
        new = signals.answers[len(state.clarification_answers) :]
        state.clarification_answers.extend(new)
        events.append(Event("clarification_answered", {"answers": new}))
    return events


def expire_approvals(state: TaskState, now: datetime) -> None:
    for approval in state.approvals:
        if approval.status == "pending":
            approval.status = "expired"
            approval.decided_at = now
