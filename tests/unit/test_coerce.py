"""Lists and objects sent as strings by local models are parsed where the schema expects them (found on the first GPU
run: the Intake agent sent its criteria as a Python literal in a string, seven times, until it ran out of steps)."""

from __future__ import annotations

from engineering_agents.domain.models import Intake, Plan
from engineering_agents.llm.coerce import coerce_for
from engineering_agents.tools.impl import FormatArgs, TestsArgs


def test_nested_python_literal_and_json_strings() -> None:
    raw = {
        "summary": "s",
        "task_kind": "feature",
        "criteria": "[{'id': 'AC1', 'text': 'buckets are configurable', 'kind': 'behaviour'}]",
        "risks": '["public_api_change"]',
        "needs_clarification": False,
    }
    intake = Intake.model_validate(coerce_for(Intake, raw))
    assert intake.criteria[0].id == "AC1" and intake.risks == ["public_api_change"]


def test_deeper_levels_and_tool_arguments() -> None:
    raw = {"summary": "p", "subtasks": [{"id": "S1", "goal": "g", "files": "['app/a.py']", "criteria": '["AC1"]'}]}
    plan = Plan.model_validate(coerce_for(Plan, raw))
    assert plan.subtasks[0].files == ["app/a.py"] and plan.subtasks[0].criteria == ["AC1"]
    assert TestsArgs.model_validate(coerce_for(TestsArgs, {"selection": "['tests/test_a.py']"})).selection == [
        "tests/test_a.py"
    ]


def test_strings_that_are_strings_stay_strings() -> None:
    raw = {"summary": "[draft] fix the bug", "task_kind": "bug_fix"}
    assert coerce_for(Intake, raw)["summary"] == "[draft] fix the bug"
    # not a literal: left for validation to report, never evaluated
    assert coerce_for(FormatArgs, {"paths": "[__import__('os').system('x')]"})["paths"].startswith("[__import__")


def test_bullet_lists_for_lists_of_text_and_shape_hints_for_the_rest() -> None:
    # found on the GPU runs: the Intake agent sent every list as a Markdown bullet list
    from pydantic import ValidationError

    from engineering_agents.agents.loop import shape_hints

    raw = {
        "summary": "s",
        "task_kind": "dependency_upgrade",
        "criteria": "- [AC1] ledgerfmt is upgraded",
        "risks": "- [dependency_change]\n- `config_change`",
        "questions": "- Should totals use parentheses?",
        "constraints": "needs approval",
    }
    fixed = coerce_for(Intake, raw)
    assert fixed["risks"] == ["dependency_change", "config_change"]
    assert fixed["questions"] == ["Should totals use parentheses?"] and fixed["constraints"] == ["needs approval"]
    assert fixed["criteria"] == raw["criteria"]  # objects are never guessed from prose...
    try:
        Intake.model_validate(fixed)
    except ValidationError as exc:
        hint = shape_hints(Intake, exc)
    assert 'criteria = [{"id": "...", "text": "..."' in hint  # ...the model is told the exact shape instead
