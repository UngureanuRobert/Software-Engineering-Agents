"""Which of the intake's open questions go to the requester (pure functions).

A clarification stops the task until a person answers, so it is kept for decisions the issue itself shows to be open:
it names alternatives without choosing, defers a value or rule to someone else or to information not given, or
contradicts itself. On the development run with a 30B model the intake also stopped clear issues with questions about
how to build the change (eager loading or joins, the encoding of an opaque cursor) or questions the issue answers; a
first version of this policy, which asked the agent for values and behaviours the issue "leaves open", made it ask on
16 of 23 clear development tasks, since almost every detail is unmentioned somewhere. Here a question goes to the
requester only if it is of one of those three kinds and quotes the issue's (or an earlier answer's) words that show it
is open; every other question becomes a decision the team takes, recorded in ``assumptions`` and shown in the pull
request.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from engineering_agents.domain.models import Intake, OpenQuestion

REQUESTER_KINDS = frozenset({"alternatives", "deferred", "contradiction"})
MIN_QUOTE = 4
QUOTE_MARKS = re.compile(r"[`'\"“”‘’«»]")
ELLIPSIS = re.compile(r"\.\.\.|…")
WORD = re.compile(r"\w+")
EDGE = " .,;:!?-–—"


def _norm(text: str) -> str:
    text = QUOTE_MARKS.sub("", text.casefold())
    return re.sub(r"\s+", " ", text).strip(EDGE)


def quoted(quote: str, source: str) -> bool:
    """The quote appears in the source, ignoring case, quote marks, spacing and an elision ("..."). A copying slip
    is tolerated: at least 85 % of the quote's words appear, in order, in one stretch of the source (a 30B model
    quoted a sentence with one word added from the next one). A paraphrase is not; quotes of under three words must
    be exact."""
    text = _norm(source)
    parts = [p for p in (_norm(part) for part in ELLIPSIS.split(quote)) if p]
    if not parts or sum(len(p) for p in parts) < MIN_QUOTE:
        return False
    if all(p in text for p in parts):
        return True
    words, source_words = WORD.findall(" ".join(parts)), WORD.findall(text)
    if len(words) < 3:
        return False
    span = len(words) + max(2, len(words) // 5)
    for start in range(len(source_words)):
        blocks = SequenceMatcher(None, source_words[start : start + span], words, autojunk=False).get_matching_blocks()
        if sum(block.size for block in blocks) >= 0.85 * len(words):
            return True
    return False


def _why_not(question: OpenQuestion, source: str) -> str:
    if question.kind not in REQUESTER_KINDS:
        return "the issue does not leave it open: the team decides"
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
