"""Which of the intake's open questions reach the requester (orchestrator/clarify.py)."""

from __future__ import annotations

from engineering_agents.agents.loop import finish_schema
from engineering_agents.domain.models import Intake, OpenQuestion
from engineering_agents.orchestrator.clarify import quoted, settle_clarification

ISSUE = """Title: Loyalty discount
Marketing wants a loyalty discount for returning customers. It should be 10% or maybe 15% (Anna will confirm),
and only for orders above the threshold we discussed in the meeting. Listing `GET /orders` must stay as fast."""


def intake(*questions: OpenQuestion, ask: bool = True) -> Intake:
    return Intake(summary="s", open_questions=list(questions), needs_clarification=ask)


def q(kind: str, quote: str, text: str = "?", assumption: str = "") -> OpenQuestion:
    return OpenQuestion(question=text, kind=kind, issue_quote=quote, assumption=assumption)  # type: ignore[arg-type]


def test_quote_matching_tolerates_case_spacing_marks_and_elision() -> None:
    assert quoted("10% or maybe 15%   (anna will confirm)", ISSUE)
    assert quoted('"the threshold we discussed in the meeting"', ISSUE)
    assert quoted("GET /orders must stay", ISSUE)  # backticks removed on both sides
    assert quoted("It should be 10% ... (Anna will confirm)", ISSUE)
    assert quoted("only for orders above the treshold we discussed in the meeting", ISSUE)  # one typo
    # found on the intake check with the 30B model: a sentence quoted with a word added from the next one
    assert quoted("It should probably be 10% or maybe 15% (Anna will confirm), and only for orders above the", ISSUE)
    assert not quoted("", ISSUE) and not quoted("10%", ISSUE)  # too short to show anything
    assert not quoted("must stay slow", ISSUE)  # short quotes must be exact
    assert not quoted("the cursor must be base64", ISSUE)
    assert not quoted("the threshold we talked about at last week's meeting", ISSUE)  # a paraphrase
    assert not quoted("orders above the threshold must be free of coupons and VAT", ISSUE)  # starts true, then not


def test_requester_questions_with_the_issues_words_are_asked() -> None:
    settled, dropped = settle_clarification(
        intake(
            q("deferred", "the threshold we discussed in the meeting", "What is the threshold?"),
            q("alternatives", "10% or maybe 15%", "10% or 15%?"),
        ),
        ISSUE,
    )
    assert settled.needs_clarification and settled.questions == ["What is the threshold?", "10% or 15%?"]
    assert dropped == [] and settled.assumptions == []


def test_implementation_choices_become_assumptions() -> None:
    settled, dropped = settle_clarification(
        intake(
            q("unspecified", "GET /orders must stay as fast", "Eager loading or joins?", "eager loading"),
            q("unspecified", "loyalty discount", "Where does the code go?"),
        ),
        ISSUE,
    )
    assert not settled.needs_clarification and settled.questions == []
    assert settled.assumptions == ["eager loading", "decided by the team: Where does the code go?"]
    assert dropped == [
        "Eager loading or joins? (the issue does not leave it open: the team decides)",
        "Where does the code go? (the issue does not leave it open: the team decides)",
    ]


def test_a_question_without_the_issues_words_is_not_asked() -> None:
    settled, dropped = settle_clarification(
        intake(q("deferred", "the maximum cursor length", "How long may the cursor be?", "256 characters")), ISSUE
    )
    assert not settled.needs_clarification and settled.assumptions == ["256 characters"]
    assert dropped == ["How long may the cursor be? (no words of the issue show it is open)"]


def test_only_the_grounded_questions_are_asked_the_rest_are_assumed() -> None:
    settled, dropped = settle_clarification(
        intake(
            q("deferred", "10% or maybe 15%", "10% or 15%?"),
            q("unspecified", "loyalty discount", "A new table?", "a column on users"),
        ),
        ISSUE,
    )
    assert settled.needs_clarification and settled.questions == ["10% or 15%?"]
    assert settled.assumptions == ["a column on users"] and len(dropped) == 1


def test_an_earlier_answer_can_be_quoted() -> None:
    question = q("contradiction", "15% but never with coupons", "Coupons were said to stack: which holds?")
    assert not settle_clarification(intake(question), ISSUE)[0].needs_clarification
    settled, _ = settle_clarification(intake(question), ISSUE + "\n15% but never with coupons")
    assert settled.needs_clarification


def test_no_clarification_requested_keeps_the_teams_decisions() -> None:
    settled, dropped = settle_clarification(
        intake(q("deferred", "10% or maybe 15%", "10% or 15%?", "10%"), ask=False), ISSUE
    )
    assert not settled.needs_clarification and settled.questions == [] and settled.assumptions == ["10%"]
    assert dropped == []


def test_bare_questions_without_open_questions_do_not_stop_the_task() -> None:
    legacy = Intake(summary="s", needs_clarification=True, questions=["Which one?"])
    settled, dropped = settle_clarification(legacy, ISSUE)
    assert not settled.needs_clarification and settled.questions == []
    assert dropped == ["Which one? (not stated as an open question with the issue's words)"]
    settled, dropped = settle_clarification(Intake(summary="s", needs_clarification=True), ISSUE)
    assert not settled.needs_clarification and dropped == ["clarification requested without a question"]


def test_questions_are_not_part_of_the_agents_answer_schema() -> None:
    schema = finish_schema(Intake)
    assert "questions" not in schema["properties"] and "ambiguities" not in schema["properties"]
    order = list(schema["properties"])
    assert order.index("assumptions") < order.index("open_questions") < order.index("needs_clarification")
    assert {"open_questions", "assumptions", "needs_clarification"} <= set(schema["properties"])
    kinds = schema["$defs"]["OpenQuestion"]["properties"]["kind"]["enum"]
    assert kinds == ["alternatives", "deferred", "contradiction", "unspecified"]
