"""Which of the intake's open questions go to the requester (pure functions).

A clarification stops the task until a person answers, so it is kept for what only the requester can decide: a value
the issue leaves open, two behaviours it allows, or requirements that cannot all hold. On the development runs with a
30B model, the intake also stopped clear issues with questions about how to build the change (eager loading or
joins, the encoding of an opaque cursor) or questions the issue answers. Here a question goes to the requester only
if it is of a requester's kind and quotes the words of the issue (or of an earlier answer) that leave it open; every
other question becomes a decision the team takes, recorded in ``assumptions`` and shown in the pull request.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from engineering_agents.domain.models import Intake, OpenQuestion

REQUESTER_KINDS = frozenset({"missing_value", "open_behaviour", "conflict"})
MIN_QUOTE = 4
QUOTE_MARKS = re.compile(r"[`'\"“”‘’«»]")
ELLIPSIS = re.compile(r"\.\.\.|…")
EDGE = " .,;:!?-–—"


def _norm(text: str) -> str:
    text = QUOTE_MARKS.sub("", text.casefold())
    return re.sub(r"\s+", " ", text).strip(EDGE)


def quoted(quote: str, source: str) -> bool:
    """The quote appears in the source, ignoring case, quote marks, spacing and an elision ("..."). A copying slip
    (a typo, a dropped word) is tolerated: some stretch of the source starting at a word is at least 90 % similar to
    the quote. A paraphrase is not."""
    text = _norm(source)
    parts = [p for p in (_norm(part) for part in ELLIPSIS.split(quote)) if p]
    if not parts or sum(len(p) for p in parts) < MIN_QUOTE:
        return False
    if all(p in text for p in parts):
        return True
    whole = " ".join(parts)
    size = len(whole) + len(whole) // 10
    starts = [0] + [m.end() for m in re.finditer(" ", text)]
    return any(SequenceMatcher(None, text[s : s + size], whole, autojunk=False).ratio() >= 0.9 for s in starts)


def _why_not(question: OpenQuestion, source: str) -> str:
    if question.kind not in REQUESTER_KINDS:
        return "how to build it is the team's decision"
    if not quoted(question.issue_quote, source):
        return "no words of the issue show it is open"
    return ""


def settle_clarification(intake: Intake, source: str) -> tuple[Intake, list[str]]:
    """The intake with ``questions`` set to the questions for the requester and ``needs_clarification`` true only if
    there is one; the other open questions become assumptions. ``source`` is the requester's text (title, issue,
    earlier answers). Returns the settled intake and, for the audit, each question that was not asked and why."""
    asked: list[str] = []
    assumptions = list(intake.assumptions)
    dropped: list[str] = []
    for question in intake.open_questions:
        reason = _why_not(question, source)
        if intake.needs_clarification and not reason:
            asked.append(question.question)
            continue
        assumption = question.assumption.strip() or f"decided by the team: {question.question}"
        if assumption not in assumptions:
            assumptions.append(assumption)
        if intake.needs_clarification:
            dropped.append(f"{question.question} ({reason})")
    if intake.needs_clarification and not intake.open_questions:
        dropped += [f"{q} (not stated as an open question with the issue's words)" for q in intake.questions]
        if not intake.questions:
            dropped.append("clarification requested without a question")
    settled = intake.model_copy(
        update={"questions": asked, "needs_clarification": bool(asked), "assumptions": assumptions}
    )
    return settled, dropped
