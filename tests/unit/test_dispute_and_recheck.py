"""Two fixes from the first fresh held-out run: an engineer who rightly declines the reviewers' findings no longer loses
its candidate, and an issue that says a decision is not taken yet gets the intake to look at it again."""

from __future__ import annotations

from engineering_agents.agents.prompts import build_prompt
from engineering_agents.domain.models import (
    Intake,
    Mode,
    Node,
    NodeKind,
    Outcome,
    ReviewVerdict,
    TaskSpecInput,
    TaskState,
)
from engineering_agents.orchestrator import supervisor as sv
from engineering_agents.orchestrator.clarify import undecided_sentences
from tests.unit.test_ensemble import NOW, World, new_state, run

CHANGES = ReviewVerdict(
    verdict="request_changes",
    summary="release() lowers the stock",
    findings=[{"severity": "blocker", "category": "logic", "file": "app/a.py", "line": 3, "message": "wrong call"}],
)
APPROVE = ReviewVerdict(verdict="approve", summary="the answer is right")


def declines(node: Node) -> bool:
    """Engineers make their change, but change nothing for review findings."""
    return not node.instructions.startswith("The reviewers asked")


def test_the_reviewers_read_the_engineer_s_answer_and_approve() -> None:
    world = World(edits=declines, reviews=[CHANGES, APPROVE])
    state = new_state(candidates=2)
    command = run(state, world)
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.DELIVERED
    assert state.head == "candidate-1-v1" and state.disputed_findings == []
    assert sum(1 for n in world.seen if n.kind == NodeKind.REVIEW) == 2


def test_independent_tests_settle_a_dispute_that_remains() -> None:
    world = World(
        edits=declines,
        reviews=[CHANGES, CHANGES],
        informative=["it::a"],
        independent={"candidate-1": ["it::a"], "candidate-2": ["it::a"]},
    )
    state = new_state(candidates=2)
    command = run(state, world)
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.DELIVERED
    assert state.chosen == "candidate-1" and state.disputed_findings == ["[blocker/logic] app/a.py:3 wrong call"]
    assert sum(1 for n in world.seen if n.kind == NodeKind.CROSS_CHECK) == 1  # the results were still fresh


def test_without_independent_tests_a_dispute_moves_on_to_the_next_candidate() -> None:
    world = World(edits=declines, reviews=[CHANGES, CHANGES, APPROVE], tests_tree="base")
    state = new_state(candidates=2)
    command = run(state, world)
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.DELIVERED
    assert state.rejected_candidates == ["candidate-1"] and state.chosen == "candidate-2"
    assert state.disputed_findings == []


def test_a_change_made_since_the_cross_check_is_checked_again_before_the_dispute_is_settled() -> None:
    fixes: list[Node] = []

    def first_fix_only(node: Node) -> bool:
        if node.instructions.startswith("The reviewers asked"):
            fixes.append(node)
            return len(fixes) == 1
        return True

    world = World(
        edits=first_fix_only,
        reviews=[CHANGES, CHANGES, CHANGES],
        informative=["it::a"],
        independent={"candidate-1": ["it::a"], "candidate-2": []},
    )
    state = new_state(candidates=2)
    command = run(state, world)
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.DELIVERED
    assert state.head == "candidate-1-v2" and state.disputed_findings
    assert sum(1 for n in world.seen if n.kind == NodeKind.CROSS_CHECK) == 2
    assert state.candidate("candidate-1").checked_tree == "candidate-1-v2"  # type: ignore[union-attr]


def test_the_second_review_shows_the_findings_and_the_engineer_s_answer() -> None:
    state = TaskState(spec=TaskSpecInput(task_id="t", repo="r", issue="x" * 50, mode=Mode.ENSEMBLE), base_sha="b")
    state.nodes = [
        Node(id="N1-engineer", kind=NodeKind.ENGINEER, agent="candidate", instructions="The reviewers asked: X"),
        Node(id="N2-review", kind=NodeKind.REVIEW, agent="reviewer"),
    ]
    state.review_declined, state.engineer_reply = True, "release() adds stock: line 18 is stock += quantity"
    prompt = build_prompt(state, NodeKind.REVIEW, "N2-review", {"diff": "d"})
    assert "The reviewers asked: X" in prompt and "line 18 is stock += quantity" in prompt
    assert "Keep a finding only if the answer is wrong" in prompt


UNDECIDED_ISSUE = (
    "Orders above a threshold ship for free. The fee and the threshold are not decided yet: logistics is still "
    "negotiating and will send us both numbers."
)


def test_undecided_wording_is_found_and_clear_issues_are_left_alone() -> None:
    assert undecided_sentences(UNDECIDED_ISSUE) == [
        "The fee and the threshold are not decided yet:",
        "logistics is still negotiating and will send us both numbers.",
    ]
    assert undecided_sentences("Coupons can be redeemed once too often. Please add a regression test.") == []
    assert undecided_sentences("The final wording is TBD.") == ["The final wording is TBD."]


def recheck_state(issue: str) -> TaskState:
    spec = TaskSpecInput(task_id="t", repo="r", issue=issue, mode=Mode.ENSEMBLE)
    state = TaskState(spec=spec, base_sha="base", head="base")
    sv.start(state, NOW)
    return state


def test_an_intake_that_asked_nothing_looks_at_undecided_words_once_more() -> None:
    world = World()
    state = recheck_state(UNDECIDED_ISSUE)
    command = run(state, world, until=lambda c: any(n.kind == NodeKind.ANALYZE for n in c.nodes))
    intakes = [n for n in world.seen if n.kind == NodeKind.INTAKE]
    assert len(intakes) == 2 and intakes[0].instructions == ""
    assert "not decided yet" in intakes[1].instructions and "kind deferred" in intakes[1].instructions
    assert isinstance(command, sv.RunNodes) and state.intake_rechecked  # the second answer stands: no third look


def test_a_question_from_the_second_look_goes_to_the_requester() -> None:
    asked = Intake(
        summary="s",
        criteria=[{"id": "AC1", "text": "free shipping above the threshold"}],  # type: ignore[list-item]
        open_questions=[
            {
                "question": "What are the fee and the threshold?",
                "kind": "deferred",
                "issue_quote": "The fee and the threshold are not decided yet",
            }
        ],  # type: ignore[list-item]
        needs_clarification=True,
    )

    class SecondLookAsks(World):
        def output(self, state: TaskState, node: Node):  # type: ignore[no-untyped-def]
            result = super().output(state, node)
            if node.kind == NodeKind.INTAKE and node.instructions:
                result.output = {"intake": asked.model_dump()}
            return result

    state = recheck_state(UNDECIDED_ISSUE)
    command = run(state, SecondLookAsks())
    assert isinstance(command, sv.AwaitClarification)
    assert command.questions == ["What are the fee and the threshold?"]


def test_clear_issues_get_no_second_look() -> None:
    world = World()
    state = recheck_state("Coupons can be redeemed once more than max_redemptions. Please add a regression test.")
    run(state, world, until=lambda c: any(n.kind == NodeKind.ANALYZE for n in c.nodes))
    assert sum(1 for n in world.seen if n.kind == NodeKind.INTAKE) == 1 and not state.intake_rechecked
