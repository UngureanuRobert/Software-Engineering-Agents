"""`engineering-agents bench intake`: the real intake node and clarification policy on development tasks, with a scripted model."""

from __future__ import annotations

from pathlib import Path

import pytest

from engineering_agents.config import Settings
from engineering_agents.engine.runtime import build_runtime
from engineering_agents.evals.intake_bench import IntakeRun, run_intake_check
from engineering_agents.llm.fake import ScriptedProvider, finish
from engineering_agents.llm.types import LLMRequest, LLMResponse

pytestmark = pytest.mark.slow

BASE = {"summary": "s", "criteria": [{"id": "AC1", "text": "works"}], "needs_clarification": True}


def answer(request: LLMRequest) -> LLMResponse:
    issue = request.messages[0].content
    if "loyalty discount" in issue:  # ambiguous: the issue's own words leave the rate open
        question = {
            "question": "10% or 15%?",
            "kind": "deferred",
            "issue_quote": "10% or maybe 15% (Anna will confirm)",
            "assumption": "",
        }
    else:  # clear: a question about how to build it
        question = {
            "question": "Eager loading or explicit joins?",
            "kind": "unspecified",
            "issue_quote": "",
            "assumption": "eager loading",
        }
    return finish(**BASE, open_questions=[question])


async def test_intake_check_scores_asking_against_the_tasks(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    runtime = build_runtime(settings, provider=ScriptedProvider(default=answer), with_sandbox=False)
    run = await run_intake_check(
        runtime,
        ids=["shopapi-loyalty-discount", "shopapi-orders-n-plus-one"],
        output=tmp_path / "intake.json",
        progress=lambda _: None,
    )
    results = {r.task_id: r for r in run.results}
    loyalty, n_plus_one = results["shopapi-loyalty-discount"], results["shopapi-orders-n-plus-one"]
    assert loyalty.asked and loyalty.correct and loyalty.questions == ["10% or 15%?"]
    assert not n_plus_one.asked and n_plus_one.correct and n_plus_one.assumptions == ["eager loading"]
    assert n_plus_one.model_asked and loyalty.model_asked  # the agent asked; the policy kept only one
    assert run.summary["model_asked_on_clear"] == "1/1"
    assert n_plus_one.not_asked == [
        "Eager loading or explicit joins? (the issue does not leave it open: the team decides)"
    ]
    assert run.summary["asked_on_ambiguous"] == "1/1" and run.summary["asked_on_clear"] == "0/1"
    saved = IntakeRun.model_validate_json((tmp_path / "intake.json").read_text(encoding="utf-8"))
    assert [r.task_id for r in saved.results] == ["shopapi-loyalty-discount", "shopapi-orders-n-plus-one"]


async def test_held_out_tasks_are_not_offered(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    runtime = build_runtime(settings, provider=ScriptedProvider(default=answer), with_sandbox=False)
    with pytest.raises(ValueError, match="unknown task ids: shopapi-password-policy-conflict"):
        await run_intake_check(
            runtime, ids=["shopapi-password-policy-conflict"], output=tmp_path / "i.json", progress=lambda _: None
        )
