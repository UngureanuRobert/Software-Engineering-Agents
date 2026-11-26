"""The supervisor's decisions, driven with synthetic node results (no agents, no sandbox)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from engineering_agents.domain.models import (
    Failure,
    FailureClass,
    Intake,
    Mode,
    NodeKind,
    NodeResult,
    OpenQuestion,
    Outcome,
    Plan,
    StageResult,
    Subtask,
    TaskSpecInput,
    TaskState,
    ValidationReport,
)
from engineering_agents.engine.protocol import Signals
from engineering_agents.orchestrator import supervisor as sv
from engineering_agents.orchestrator.planning import fallback_plan, validate_plan

NOW = datetime(2026, 11, 15, 12, tzinfo=UTC)
INTAKE = Intake(summary="fix it", task_kind="bug_fix", criteria=[{"id": "AC1", "text": "works"}])  # type: ignore[list-item]
PLAN = Plan(
    subtasks=[
        Subtask(id="S1", goal="fix", files=["app/a.py"], criteria=["AC1"]),
        Subtask(id="T1", kind="tests", goal="tests", criteria=["AC1"]),
    ]
)


def new_state(mode: Mode = Mode.GRAPH) -> TaskState:
    state = TaskState(
        spec=TaskSpecInput(task_id="t", repo="r", issue="x" * 50, mode=mode),
        base_sha="base",
        head="base",
        repo_files=["app/a.py", "app/b.py", "tests/test_a.py"],
        packages=["app"],
    )
    sv.start(state, NOW)
    return state


def report(
    ok: bool, failures: list[Failure] | None = None, approvals: list[str] | None = None, tree: str = "head"
) -> dict[str, Any]:
    return {
        "report": ValidationReport(
            tree=tree,
            kind="fast",
            ok=ok,
            stages=[StageResult(name="s", ok=ok)],
            failures=failures or [],
            approvals_needed=approvals or [],
        ).model_dump(mode="json")
    }


def run(
    state: TaskState,
    outputs: dict[NodeKind, dict[str, Any]],
    ok: dict[NodeKind, bool] | None = None,
    *,
    stop_before: NodeKind | None = None,
) -> Any:
    """Decide; complete every node it asks for with the given outputs; return the first non-RunNodes decision,
    or the RunNodes command that would start a node of kind ``stop_before``."""
    command = sv.decide(state, NOW)
    while isinstance(command, sv.RunNodes):
        if stop_before is not None and any(n.kind == stop_before for n in command.nodes):
            return command
        sv.mark_running(state, command.nodes, NOW)
        for node in command.nodes:
            success = (ok or {}).get(node.kind, True)
            tree = f"tree-{node.id}" if node.kind in (NodeKind.IMPLEMENT, NodeKind.WRITE_TESTS) else ""
            if node.kind == NodeKind.MERGE:
                tree = f"merged-{node.id}"
            sv.apply(
                state, NodeResult(node_id=node.id, ok=success, tree_out=tree, output=outputs.get(node.kind, {})), NOW
            )
        command = sv.decide(state, NOW)
    return command


def kinds(state: TaskState) -> list[str]:
    return [n.kind.value for n in state.nodes]


def failure(fp: str, cls: FailureClass | None, file: str = "app/a.py") -> Failure:
    return Failure(fingerprint=fp, stage="suite", file=file, classification=cls, message="boom")


def test_graph_happy_path() -> None:
    state = new_state()
    outputs = {
        NodeKind.BASELINE: report(True),
        NodeKind.INTAKE: {"intake": INTAKE.model_dump()},
        NodeKind.ANALYZE: {"repo_map": {"summary": "m"}},
        NodeKind.PLAN: {"plan": PLAN.model_dump()},
        NodeKind.VALIDATE: report(True),
        NodeKind.REVIEW: {"verdict": {"verdict": "approve"}},
        NodeKind.FULL_VALIDATION: report(True),
        NodeKind.DELIVER: {"delivery": {"branch": "b", "commit": "c", "pr_title": "t", "pr_body_artifact": "a"}},
    }
    command = run(state, outputs)
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.DELIVERED
    assert kinds(state) == [
        "baseline",
        "intake",
        "analyze",
        "plan",
        "implement",
        "write_tests",
        "merge",
        "validate",
        "review",
        "full_validation",
        "deliver",
    ]
    implement, tests = state.nodes_of(NodeKind.IMPLEMENT)[0], state.nodes_of(NodeKind.WRITE_TESTS)[0]
    assert implement.lane != tests.lane  # in parallel, on separate lanes


LOYALTY_ISSUE = "Returning customers get a loyalty discount of 10% or maybe 15% (Anna will confirm)."


def unclear_state() -> TaskState:
    state = new_state()
    state.spec = state.spec.model_copy(update={"issue": LOYALTY_ISSUE})
    return state


def test_clarification_round_trip() -> None:
    state = unclear_state()
    question = OpenQuestion(
        question="10% or 15%?", kind="missing_value", issue_quote="10% or maybe 15% (Anna will confirm)"
    )
    unclear = INTAKE.model_copy(update={"needs_clarification": True, "open_questions": [question]})
    command = run(state, {NodeKind.BASELINE: report(True), NodeKind.INTAKE: {"intake": unclear.model_dump()}})
    assert isinstance(command, sv.AwaitClarification) and command.questions == ["10% or 15%?"]
    sv.apply_signals(state, Signals(answers=["15%"]), NOW)
    command = sv.decide(state, NOW)
    assert isinstance(command, sv.RunNodes) and command.nodes[0].kind == NodeKind.INTAKE
    # no answer -> the task stops with the questions
    other = unclear_state()
    run(other, {NodeKind.BASELINE: report(True), NodeKind.INTAKE: {"intake": unclear.model_dump()}})
    command = sv.decide(other, NOW)
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.NEEDS_CLARIFICATION


def test_implementation_question_does_not_stop_the_task() -> None:
    state = unclear_state()
    question = OpenQuestion(
        question="Eager loading or explicit joins?",
        kind="implementation_choice",
        issue_quote="loyalty discount",
        assumption="eager loading, as elsewhere in the services",
    )
    asked = INTAKE.model_copy(update={"needs_clarification": True, "open_questions": [question]})
    outputs = {NodeKind.BASELINE: report(True), NodeKind.INTAKE: {"intake": asked.model_dump()}}
    command = run(state, outputs, stop_before=NodeKind.ANALYZE)
    assert isinstance(command, sv.RunNodes) and command.nodes[0].kind == NodeKind.ANALYZE
    assert state.intake is not None and not state.intake.needs_clarification and state.intake.questions == []
    assert state.intake.assumptions == ["eager loading, as elsewhere in the services"]
    assert not state.clarification_requested


PRELUDE = {
    NodeKind.BASELINE: report(True),
    NodeKind.INTAKE: {"intake": INTAKE.model_dump()},
    NodeKind.ANALYZE: {"repo_map": {"summary": "m"}},
    NodeKind.PLAN: {"plan": PLAN.model_dump()},
}


def _to_validation(state: TaskState, validation: dict[str, Any], stop_before: NodeKind | None = None) -> Any:
    """Run the prelude and the first validation, then stop before the next node of ``stop_before``."""
    first = run(state, PRELUDE, stop_before=NodeKind.VALIDATE)
    sv.mark_running(state, first.nodes, NOW)
    for node in first.nodes:
        sv.apply(state, NodeResult(node_id=node.id, ok=True, output=validation), NOW)
    return run(state, {}, stop_before=stop_before) if stop_before else sv.decide(state, NOW)


def test_failures_are_triaged_then_routed() -> None:
    state = new_state()
    command = _to_validation(state, report(False, [failure("f1", None)]))
    # ambiguous failure -> Failure Analysis first
    assert isinstance(command, sv.Finish) or state.nodes[-1].kind in (NodeKind.IMPLEMENT, NodeKind.ANALYZE_FAILURE)
    assert NodeKind.ANALYZE_FAILURE.value in kinds(state)


def test_code_and_test_failures_go_to_the_right_agents() -> None:
    state = new_state()
    failures = [
        failure("c1", FailureClass.CODE),
        failure("t1", FailureClass.TEST, "tests/test_a.py"),
        failure("s1", FailureClass.STATIC, "tests/test_a.py"),
    ]
    command = _to_validation(state, report(False, failures))
    assert isinstance(command, sv.RunNodes)
    repair = command.nodes
    assert {n.kind for n in repair} == {NodeKind.IMPLEMENT, NodeKind.WRITE_TESTS}
    tests_node = next(n for n in repair if n.kind == NodeKind.WRITE_TESTS)
    assert "s1" in tests_node.instructions and "t1" in tests_node.instructions


def test_repeated_failure_triggers_replan_then_escalation() -> None:
    state = new_state()
    same = report(False, [failure("same", FailureClass.CODE)])
    command = _to_validation(state, same)
    for _ in range(10):
        command = run(state, {NodeKind.VALIDATE: same, NodeKind.PLAN: {"plan": PLAN.model_dump()}})
        if isinstance(command, sv.Finish):
            break
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.ESCALATED
    assert state.usage.plan_revisions == state.spec.budgets.plan_revisions
    assert kinds(state).count("plan") >= 2


def _complete_unchanged(
    state: TaskState, command: Any, outputs: dict[NodeKind, dict[str, Any]], stop_at: NodeKind | None = None
) -> Any:
    """Complete every node the supervisor asks for without changing the code, until it asks for a validation, for a
    node of kind ``stop_at``, or for something other than nodes."""
    stops = {NodeKind.VALIDATE, stop_at}
    while isinstance(command, sv.RunNodes) and all(n.kind not in stops for n in command.nodes):
        sv.mark_running(state, command.nodes, NOW)
        for node in command.nodes:
            tree = state.head if node.kind in (NodeKind.IMPLEMENT, NodeKind.WRITE_TESTS, NodeKind.MERGE) else ""
            result = NodeResult(node_id=node.id, ok=True, tree_out=tree, output=outputs.get(node.kind, {}))
            sv.apply(state, result, NOW)
        command = sv.decide(state, NOW)
    return command


def test_a_round_that_changes_nothing_is_not_validated_again() -> None:
    # found on the development run with a 30B model: repair rounds that changed nothing were validated again and
    # again (the same tree, the same failures) and replanned, for up to 40 more minutes per task
    state = new_state()
    first = run(state, PRELUDE, stop_before=NodeKind.VALIDATE)
    failing = report(False, [failure("c1", FailureClass.CODE)], tree=state.head)
    sv.mark_running(state, first.nodes, NOW)
    sv.apply(state, NodeResult(node_id=first.nodes[0].id, ok=True, output=failing), NOW)
    repair = sv.decide(state, NOW)
    assert isinstance(repair, sv.RunNodes) and repair.nodes[0].kind == NodeKind.IMPLEMENT
    # the repair changes nothing: the plan is revised at once, without validating the same tree again
    command = _complete_unchanged(state, repair, {}, stop_at=NodeKind.PLAN)
    assert isinstance(command, sv.RunNodes) and command.nodes[0].kind == NodeKind.PLAN
    assert "changed nothing" in command.nodes[0].instructions and state.usage.plan_revisions == 1
    assert kinds(state).count("validate") == 1
    # the revised plan changes nothing either: the task stops
    command = _complete_unchanged(state, command, {NodeKind.PLAN: {"plan": PLAN.model_dump()}})
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.ESCALATED
    assert "the revised plan changed nothing" in command.reason and kinds(state).count("validate") == 1


def test_linear_repair_that_changes_nothing_stops_without_revalidating() -> None:
    state = new_state(Mode.LINEAR)
    prelude = {k: v for k, v in PRELUDE.items() if k != NodeKind.PLAN}
    first = run(state, prelude, stop_before=NodeKind.VALIDATE)
    failing = report(False, [failure("c1", FailureClass.CODE)], tree=state.head)
    sv.mark_running(state, first.nodes, NOW)
    sv.apply(state, NodeResult(node_id=first.nodes[0].id, ok=True, output=failing), NOW)
    command = _complete_unchanged(state, sv.decide(state, NOW), {})
    assert isinstance(command, sv.Finish) and "its repair pass changed nothing" in command.reason
    assert kinds(state).count("validate") == 1


def test_one_rule_broken_on_several_lines_is_one_failure_round() -> None:
    # found on the first GPU run: three B007 findings in one new test file share a fingerprint (line numbers are
    # normalised); counted per occurrence they looked like a failure that survived three repairs, and the
    # supervisor replanned after a single validation instead of sending the tests back to Test Engineering
    state = new_state()
    lint = [
        Failure(
            fingerprint="b007",
            stage="static",
            file="tests/test_new.py",
            line=line,
            classification=FailureClass.STATIC,
            message="B007",
        )
        for line in (21, 51, 102)
    ]
    command = _to_validation(state, report(False, lint))
    assert isinstance(command, sv.RunNodes)
    assert [n.kind for n in command.nodes] == [NodeKind.WRITE_TESTS]
    assert state.failure_history["b007"] == 1 and state.usage.plan_revisions == 0


def test_review_changes_then_approval_gate() -> None:
    state = new_state()
    ok = report(True, approvals=["schema_migration"])
    changes = {
        "verdict": {
            "verdict": "request_changes",
            "findings": [{"severity": "major", "file": "app/a.py", "line": 3, "message": "off by one"}],
        }
    }
    first_review = _to_validation(state, ok)
    assert isinstance(first_review, sv.RunNodes) and first_review.nodes[0].kind == NodeKind.REVIEW
    sv.mark_running(state, first_review.nodes, NOW)
    sv.apply(state, NodeResult(node_id=first_review.nodes[0].id, ok=True, output=changes), NOW)
    command = run(state, {NodeKind.VALIDATE: ok}, stop_before=NodeKind.REVIEW)
    assert state.usage.review_rounds == 1
    assert any(n.kind == NodeKind.IMPLEMENT and "off by one" in n.instructions for n in state.nodes)
    command = run(state, {NodeKind.REVIEW: {"verdict": {"verdict": "approve"}}, NodeKind.VALIDATE: ok})
    assert isinstance(command, sv.AwaitApproval)
    approval = command.approvals[0]
    assert approval.kind == "schema_migration"
    sv.apply_signals(state, Signals(approvals={approval.id: ("reject", "maria", "not now")}), NOW)
    command = sv.decide(state, NOW)
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.REJECTED


def test_budget_and_cancel() -> None:
    state = new_state()
    state.usage.llm_calls = 10_000
    assert sv.decide(state, NOW).outcome == Outcome.ESCALATED  # type: ignore[union-attr]
    state = new_state()
    later = NOW + timedelta(seconds=state.spec.budgets.wall_clock_s + 1)
    assert "wall clock" in sv.decide(state, later).reason  # type: ignore[union-attr]
    state = new_state()
    sv.apply_signals(state, Signals(cancel=True), NOW)
    assert sv.decide(state, NOW).outcome == Outcome.CANCELLED  # type: ignore[union-attr]


def test_failed_round_escalates_instead_of_revalidating() -> None:
    state = new_state()
    command = run(
        state,
        {
            NodeKind.BASELINE: report(True),
            NodeKind.INTAKE: {"intake": INTAKE.model_dump()},
            NodeKind.ANALYZE: {"repo_map": {"summary": "m"}},
            NodeKind.PLAN: {"plan": PLAN.model_dump()},
        },
        ok={NodeKind.IMPLEMENT: False, NodeKind.WRITE_TESTS: False},
    )
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.ESCALATED
    assert "merge" not in kinds(state)


def test_linear_mode_is_a_fixed_pipeline() -> None:
    state = new_state(Mode.LINEAR)
    fails = report(False, [failure("x", None)])
    command = run(
        state,
        {
            NodeKind.BASELINE: report(True),
            NodeKind.INTAKE: {"intake": INTAKE.model_dump()},
            NodeKind.ANALYZE: {"repo_map": {"summary": "m", "candidates": [{"path": "app/a.py"}]}},
            NodeKind.VALIDATE: fails,
        },
    )
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.ESCALATED
    assert "plan" not in kinds(state) and "analyze_failure" not in kinds(state)
    implement, tests = state.nodes_of(NodeKind.IMPLEMENT)[0], state.nodes_of(NodeKind.WRITE_TESTS)[0]
    assert tests.depends_on == [implement.id]  # sequential
    assert state.usage.repairs == 1


def test_oracle_and_noop() -> None:
    oracle = new_state(Mode.ORACLE)
    command = run(oracle, {NodeKind.BASELINE: report(True), NodeKind.VALIDATE: report(False, [failure("f", None)])})
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.ESCALATED
    noop = new_state(Mode.NOOP)
    command = run(noop, {NodeKind.BASELINE: report(True), NodeKind.DELIVER: {}})
    assert kinds(noop) == ["baseline", "deliver"]


def test_plan_validation() -> None:
    plan, errors = validate_plan(
        Plan(
            subtasks=[
                Subtask(id="S1", goal="a", files=["./app/a.py"], criteria=["AC1"]),
                Subtask(id="S2", goal="b", files=["app/a.py", "app/missing.py"], new_files_under=["app/"]),
            ]
        ),
        INTAKE,
        ["app/a.py"],
    )
    assert not errors  # app/missing.py may be created under app/
    s2 = next(s for s in plan.subtasks if s.id == "S2")
    assert s2.depends_on == ["S1"]  # overlapping scopes are serialised
    assert any(s.kind == "tests" for s in plan.subtasks)  # a tests subtask is added
    _, errors = validate_plan(Plan(subtasks=[Subtask(id="S1", goal="a", files=["nope.py"])]), INTAKE, ["app/a.py"])
    assert any("does not exist" in e for e in errors)
    _, errors = validate_plan(
        Plan(subtasks=[Subtask(id="S1", goal="a", files=["app/a.py"], depends_on=["S1"])]), None, ["app/a.py"]
    )
    assert any("cycle" in e for e in errors)
    fallback = fallback_plan(INTAKE, None, ["app"])
    assert [s.kind for s in fallback.subtasks] == ["implement", "tests"]


def test_criteria_copied_as_whole_lines_are_reduced_to_their_ids() -> None:
    # found on the development runs: the planner wrote "AC1 (behaviour): ..." instead of "AC1"; every first plan was
    # rejected for criteria "not served by any implement subtask" and the task was planned a second time
    from engineering_agents.orchestrator.planning import normalise_criteria

    intake = Intake(
        summary="buckets",
        task_kind="feature",
        criteria=[{"id": f"AC{i}", "text": "t"} for i in (1, 2, 10)],  # type: ignore[misc]
    )
    plan, errors = validate_plan(
        Plan(
            subtasks=[
                Subtask(
                    id="S1",
                    goal="a",
                    files=["app/a.py"],
                    criteria=["AC1 (behaviour): accepts buckets", "AC10: labels", "[AC2] errors"],
                ),
            ]
        ),
        intake,
        ["app/a.py"],
    )
    assert not errors, errors
    assert plan.subtasks[0].criteria == ["AC1", "AC10", "AC2"]
    known = {"AC1", "AC10"}
    assert normalise_criteria(["AC10 x", "AC1", "AC1: again", "something else"], known) == [
        "AC10",
        "AC1",
        "something else",
    ]
    assert normalise_criteria(["AC1 x"], set()) == ["AC1 x"]
