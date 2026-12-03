"""Ensemble mode: independent engineers, the independent tests ranking their changes, and what happens when the chosen
change runs into the reviewers or a failing repair (orchestrator/supervisor.py, orchestrator/selection.py)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from engineering_agents.domain.models import (
    Failure,
    Intake,
    Mode,
    Node,
    NodeKind,
    NodeResult,
    Outcome,
    ReviewVerdict,
    TaskSpecInput,
    TaskState,
    ValidationReport,
)
from engineering_agents.orchestrator import selection
from engineering_agents.orchestrator import supervisor as sv

NOW = datetime(2026, 12, 2, 12, tzinfo=UTC)
INTAKE = Intake(summary="s", criteria=[{"id": "AC1", "text": "works"}])  # type: ignore[list-item]


def report(tree: str, ok: bool, *, approvals: list[str] | None = None, failures: int = 1) -> dict[str, Any]:
    failed = [Failure(fingerprint=f"f{i}-{tree}", stage="suite", nodeid=f"tests/t.py::t{i}") for i in range(failures)]
    out = ValidationReport(
        tree=tree,
        kind="fast",
        ok=ok,
        failures=[] if ok else failed,
        approvals_needed=approvals or [],
        changed_files=["app/a.py", "tests/test_a.py"],
    )
    return {"report": out.model_dump(mode="json")}


@dataclass
class World:
    """What every node returns. Engineers produce ``<lane>-v<n>`` trees; ``valid`` decides validation by tree."""

    valid: Callable[[str], bool] = lambda tree: True
    failures: Callable[[str], int] = lambda tree: 1
    approvals: Callable[[str], list[str]] = lambda tree: []
    edits: Callable[[Node], bool] = lambda node: True
    independent: dict[str, list[str]] = field(default_factory=dict)  # lane -> passed independent tests
    informative: list[str] = field(default_factory=list)
    reviews: list[ReviewVerdict] = field(default_factory=list)
    tests_tree: str = "independent-tests"
    seen: list[Node] = field(default_factory=list)

    def output(self, state: TaskState, node: Node) -> NodeResult:
        self.seen.append(node)
        tree, out = "", {}
        if node.kind == NodeKind.BASELINE:
            out = {"report": ValidationReport(tree="base", kind="baseline", ok=True).model_dump(mode="json")}
        elif node.kind == NodeKind.INTAKE:
            out = {"intake": INTAKE.model_dump()}
        elif node.kind == NodeKind.ANALYZE:
            out = {"repo_map": {"summary": "m"}}
        elif node.kind == NodeKind.ENGINEER:
            count = sum(1 for n in self.seen if n.kind == NodeKind.ENGINEER and n.lane == node.lane)
            tree = f"{node.lane}-v{count}" if self.edits(node) else node.tree_in
        elif node.kind == NodeKind.WRITE_TESTS:
            tree = self.tests_tree
        elif node.kind == NodeKind.VALIDATE:
            target = node.target or state.head
            out = report(target, self.valid(target), approvals=self.approvals(target), failures=self.failures(target))
        elif node.kind == NodeKind.CROSS_CHECK:
            out = {
                "informative": self.informative,
                "candidates": {
                    lane: {
                        "passed": passed,
                        "failed": [t for t in self.informative if t not in passed],
                        "messages": {t: "assert 1 == 2" for t in self.informative if t not in passed},
                    }
                    for lane, passed in self.independent.items()
                },
            }
        elif node.kind == NodeKind.REVIEW:
            verdict = self.reviews.pop(0) if self.reviews else ReviewVerdict(verdict="approve", summary="ok")
            out = {"verdict": verdict.model_dump(mode="json")}
        elif node.kind == NodeKind.FULL_VALIDATION:
            out = {"report": ValidationReport(tree=state.head, kind="full", ok=True).model_dump(mode="json")}
        elif node.kind == NodeKind.DELIVER:
            out = {"delivery": {"branch": "b", "commit": "c", "pr_title": "t", "pr_body_artifact": "a"}}
        return NodeResult(node_id=node.id, ok=True, tree_out=tree, output=out)


def new_state(candidates: int = 3) -> TaskState:
    spec = TaskSpecInput(task_id="t", repo="r", issue="x" * 50, mode=Mode.ENSEMBLE, candidates=candidates)
    state = TaskState(spec=spec, base_sha="base", head="base")
    sv.start(state, NOW)
    return state


def run(state: TaskState, world: World, *, until: Callable[[sv.RunNodes], bool] | None = None) -> Any:
    command = sv.decide(state, NOW)
    for _ in range(200):
        if not isinstance(command, sv.RunNodes) or (until is not None and until(command)):
            return command
        sv.mark_running(state, command.nodes, NOW)
        for node in command.nodes:
            sv.apply(state, world.output(state, node), NOW)
        command = sv.decide(state, NOW)
    raise AssertionError("the task did not finish")


def test_engineers_and_the_test_agent_start_together_from_the_base() -> None:
    state = new_state()
    command = run(state, World(), until=lambda c: any(n.kind == NodeKind.ENGINEER for n in c.nodes))
    kinds = [(n.kind, n.lane, n.target) for n in command.nodes]
    assert kinds == [
        (NodeKind.ENGINEER, "candidate-1", "base"),
        (NodeKind.ENGINEER, "candidate-2", "base"),
        (NodeKind.ENGINEER, "candidate-3", "base"),
        (NodeKind.WRITE_TESTS, "tests", "base"),
    ]
    # the first engineer keeps the configured temperature (greedy), the others sample
    assert [c.temperature for c in state.candidates] == [None, 0.7, 0.7]


def test_the_candidate_passing_most_credible_independent_tests_is_delivered() -> None:
    world = World(
        informative=["it::a", "it::b", "it::wrong"],
        # nobody passes it::wrong: a suspect test, it does not count
        independent={"candidate-1": ["it::a"], "candidate-2": ["it::a", "it::b"], "candidate-3": []},
    )
    state = new_state()
    command = run(state, world)
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.DELIVERED
    assert state.chosen == "candidate-2" and state.head == "candidate-2-v1"
    assert state.blind_suspect == ["it::wrong"]
    assert not any(n.kind == NodeKind.ENGINEER and n.instructions for n in world.seen)  # no repair was needed


def test_tests_that_no_candidate_passes_do_not_block_delivery() -> None:
    world = World(informative=["it::wrong"], independent={"candidate-1": [], "candidate-2": [], "candidate-3": []})
    state = new_state()
    command = run(state, world)
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.DELIVERED
    assert state.chosen == "candidate-1" and state.blind_suspect == ["it::wrong"]


def test_ties_go_to_the_change_without_an_approval_nobody_asked_for() -> None:
    world = World(approvals=lambda tree: ["config_change"] if tree.startswith("candidate-1") else [])
    state = new_state(candidates=2)
    command = run(state, world, until=lambda c: any(n.kind == NodeKind.REVIEW for n in c.nodes))
    assert isinstance(command, sv.RunNodes) and state.chosen == "candidate-2"


def test_when_no_candidate_is_valid_the_two_closest_are_repaired() -> None:
    fixed = {"candidate-3-v2"}
    world = World(
        valid=lambda tree: tree in fixed,
        failures=lambda tree: {"candidate-1-v1": 5, "candidate-2-v1": 2, "candidate-3-v1": 1}.get(tree, 1),
    )
    state = new_state()
    command = run(state, world, until=lambda c: any(n.kind == NodeKind.ENGINEER and n.instructions for n in c.nodes))
    assert isinstance(command, sv.RunNodes)
    repaired = [(n.lane, n.target) for n in command.nodes]
    assert repaired == [("candidate-3", "candidate-3-v1"), ("candidate-2", "candidate-2-v1")]
    assert "Validation of your change failed" in command.nodes[0].instructions
    finished = run(state, world)
    assert isinstance(finished, sv.Finish) and finished.outcome == Outcome.DELIVERED
    assert state.chosen == "candidate-3" and state.head == "candidate-3-v2" and state.usage.repairs == 1


def test_candidates_that_never_validate_escalate_with_the_closest_failures() -> None:
    world = World(valid=lambda tree: False, failures=lambda tree: 3 if tree.startswith("candidate-1") else 1)
    state = new_state(candidates=2)
    command = run(state, world)
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.ESCALATED
    assert "no candidate change passed validation (best: candidate-2)" in command.reason
    assert all(c.repairs == sv.CANDIDATE_REPAIRS for c in state.candidates)


def test_engineers_that_change_nothing_escalate() -> None:
    state = new_state(candidates=2)
    command = run(state, World(edits=lambda node: False))
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.ESCALATED
    assert command.reason.startswith("no engineer produced a change")


def test_a_credible_test_the_chosen_change_misses_goes_back_to_its_engineer() -> None:
    world = World(
        informative=["it::a", "it::b"],
        independent={"candidate-1": ["it::a"], "candidate-2": ["it::b"]},
    )
    state = new_state(candidates=2)
    command = run(state, world, until=lambda c: any(n.kind == NodeKind.ENGINEER and n.instructions for n in c.nodes))
    node = command.nodes[0]
    assert (node.lane, node.target) == ("candidate-1", "candidate-1-v1")  # equal scores: the first candidate
    assert "it::b: assert 1 == 2" in node.instructions and "another independent implementation" in node.instructions
    finished = run(state, world)
    assert isinstance(finished, sv.Finish) and finished.outcome == Outcome.DELIVERED
    assert state.head == "candidate-1-v2" and state.blind_repair_done


def test_a_repair_that_breaks_the_chosen_change_is_dropped() -> None:
    world = World(
        valid=lambda tree: tree != "candidate-1-v2",
        informative=["it::a", "it::b"],
        independent={"candidate-1": ["it::a"], "candidate-2": ["it::b"]},
    )
    state = new_state(candidates=2)
    command = run(state, world)
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.DELIVERED
    assert state.head == "candidate-1-v1"  # the change as it was before the repair
    assert state.validation is not None and state.validation.tree == "candidate-1-v1"


def test_review_findings_are_fixed_and_validated_before_delivery() -> None:
    changes = ReviewVerdict(
        verdict="request_changes", summary="s", findings=[{"severity": "major", "message": "handle zero"}]
    )
    world = World(reviews=[changes])
    state = new_state(candidates=2)
    command = run(state, world)
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.DELIVERED
    fixes = [n for n in world.seen if n.kind == NodeKind.ENGINEER and n.instructions]
    assert len(fixes) == 1 and "handle zero" in fixes[0].instructions and state.head == "candidate-1-v2"
    assert state.usage.review_rounds == 1


def test_a_rejected_change_makes_way_for_the_next_candidate() -> None:
    world = World(reviews=[ReviewVerdict(verdict="reject", summary="wrong approach")])
    state = new_state(candidates=2)
    command = run(state, world)
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.DELIVERED
    assert state.rejected_candidates == ["candidate-1"] and state.chosen == "candidate-2"
    assert state.head == "candidate-2-v1"


def test_rejecting_every_candidate_escalates() -> None:
    reject = ReviewVerdict(verdict="reject", summary="wrong approach")
    state = new_state(candidates=2)
    command = run(state, World(reviews=[reject, reject]))
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.ESCALATED
    assert "no other valid candidate" in command.reason


def test_without_independent_tests_the_choice_needs_no_cross_check() -> None:
    world = World(tests_tree="base")  # the test agent changed nothing
    state = new_state(candidates=2)
    command = run(state, world)
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.DELIVERED
    assert not any(n.kind == NodeKind.CROSS_CHECK for n in world.seen)


def test_selection_counts_only_credible_tests() -> None:
    state = new_state(candidates=3)
    for lane, passed in (("candidate-1", ["a"]), ("candidate-2", ["a", "b", "base"]), ("candidate-3", [])):
        state.candidates.append(
            selection.Candidate(
                lane=lane,
                tree=f"{lane}-v1",
                validation=ValidationReport(tree=f"{lane}-v1", kind="fast", ok=lane != "candidate-3"),
                blind_passed=passed,
            )
        )
    state.blind_informative = ["a", "b", "c"]  # "base" passes on the base commit: not informative
    ranked = selection.ranking(state)
    assert [(c.lane, n) for c, n in ranked] == [("candidate-2", 2), ("candidate-1", 1)]
    assert selection.credible_tests(state, [c for c, _ in ranked]) == ["a", "b"]
    assert selection.missed_credible(state, ranked[1][0]) == ["b"]


def test_the_pull_request_lists_the_change_s_own_tests_not_the_independent_ones() -> None:
    from engineering_agents.domain.models import Candidate, TestReportOut
    from engineering_agents.orchestrator.report import pr_body

    state = new_state(candidates=2)
    state.intake = INTAKE
    state.tests_report = TestReportOut(summary="s", criteria_map={"AC1": ["tests/test_spec.py::test_independent"]})
    report = ValidationReport(tree="c1", kind="fast", ok=True, new_tests=["tests/test_a.py::test_own"])
    state.candidates = [
        Candidate(lane="candidate-1", tree="c1", validation=report, blind_passed=["it::a"]),
        Candidate(lane="candidate-2", tree="c2", validation=report.model_copy(update={"ok": False})),
    ]
    state.chosen, state.validation = "candidate-1", report
    state.blind_informative, state.blind_suspect = ["it::a", "it::b"], ["it::b"]
    body = pr_body(state)
    assert "- AC1: works" in body and "`tests/test_a.py::test_own`" in body
    assert "test_independent" not in body
    assert "2 engineers resolved the issue independently; 1 change(s) passed validation" in body
    assert "1 of 2 pass on it; 1 fail on every candidate" in body


def test_a_review_without_a_verdict_is_tried_once_more() -> None:
    class NoVerdictFirst(World):
        def output(self, state: TaskState, node: Node) -> NodeResult:
            result = super().output(state, node)
            if node.kind == NodeKind.REVIEW and sum(1 for n in self.seen if n.kind == NodeKind.REVIEW) == 1:
                return NodeResult(node_id=node.id, ok=False, error="no valid report after 2 constrained answers")
            return result

    world = NoVerdictFirst()
    state = new_state(candidates=2)
    command = run(state, world)
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.DELIVERED
    assert sum(1 for n in world.seen if n.kind == NodeKind.REVIEW) == 2

    class NeverAVerdict(World):
        def output(self, state: TaskState, node: Node) -> NodeResult:
            if node.kind == NodeKind.REVIEW:
                self.seen.append(node)
                return NodeResult(node_id=node.id, ok=False, error="no valid report")
            return super().output(state, node)

    stuck = NeverAVerdict()
    state = new_state(candidates=2)
    command = run(state, stuck)
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.ESCALATED
    assert command.reason.startswith("review failed") and sum(1 for n in stuck.seen if n.kind == NodeKind.REVIEW) == 2
