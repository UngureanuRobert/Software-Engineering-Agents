"""The agent loop against an in-memory executor: finish validation, nudges, budgets, transcript positions."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, TypeVar

from pydantic import BaseModel

from engineering_agents.agents.loop import AgentRun, run_agent
from engineering_agents.domain.models import Usage
from engineering_agents.engine.protocol import LLMStepInput, LLMStepOutput, Signals, ToolCallInput, ToolCallOutput
from engineering_agents.llm.types import ToolCall

T = TypeVar("T", bound=BaseModel)


class FakeExecutor:
    def __init__(self, steps: list[list[tuple[str, dict[str, Any]]] | str]) -> None:
        self.steps = list(steps)
        self.llm_seqs: list[int] = []
        self.tool_seqs: list[int] = []
        self.appended: list[tuple[int, str]] = []
        self.trees: list[str] = []
        self.forced: list[bool] = []
        self.tools_run: list[str] = []

    async def llm_step(self, inp: LLMStepInput) -> LLMStepOutput:
        self.llm_seqs.append(inp.seq)
        self.forced.append(inp.force_finish)
        step = self.steps.pop(0) if self.steps else "nothing"
        usage = Usage(llm_calls=1, input_tokens=10, output_tokens=5)
        if isinstance(step, str):
            return LLMStepOutput(text=step, usage=usage)
        calls = [ToolCall(id=f"c{inp.seq}-{i}", name=n, arguments=a) for i, (n, a) in enumerate(step)]
        return LLMStepOutput(tool_calls=calls, usage=usage)

    async def tool_call(self, inp: ToolCallInput) -> ToolCallOutput:
        self.tool_seqs.append(inp.seq)
        self.trees.append(inp.tree)
        self.tools_run.append(inp.call.name)
        return ToolCallOutput(ok=True, content="done", tree_out=f"{inp.tree}+", changed=True)

    async def call(self, name: str, inp: BaseModel, out: type[T]) -> T:
        if name == "transcript_append":
            self.appended.append((inp.seq, inp.message.content))  # type: ignore[attr-defined]
        return out.model_validate({})

    def now(self) -> datetime:
        return datetime.now(UTC)

    async def gather(self, *aws: Awaitable[Any]) -> list[Any]:
        return list(await asyncio.gather(*aws))

    async def wait(self, condition: Callable[[], bool], timeout_s: float) -> bool:
        return condition()

    @property
    def signals(self) -> Signals:
        return Signals()


def agent_run(**overrides: Any) -> AgentRun:
    values: dict[str, Any] = {
        "task_id": "t",
        "node_id": "n",
        "agent": "reviewer",
        "prompt": "review",
        "repo": "r",
        "profile": "r",
        "base_sha": "b",
        "tree": "T0",
    }
    values.update(overrides)
    return AgentRun(**values)


async def test_finish_with_valid_output() -> None:
    ex = FakeExecutor([[("read_file", {"path": "a.py"})], [("finish", {"verdict": "approve", "summary": "ok"})]])
    outcome = await run_agent(ex, agent_run())
    assert outcome.ok and outcome.output["verdict"] == "approve"
    assert ex.llm_seqs == [1, 3] and ex.tool_seqs == [2]
    assert outcome.usage.llm_calls == 2 and outcome.usage.tool_calls == 1


async def test_invalid_finish_is_returned_to_the_model() -> None:
    ex = FakeExecutor([[("finish", {"verdict": "maybe"})], [("finish", {"verdict": "request_changes"})]])
    outcome = await run_agent(ex, agent_run())
    assert outcome.ok and outcome.output["verdict"] == "request_changes"
    assert any("invalid finish output" in text for _, text in ex.appended)


async def test_a_clarification_without_questions_is_returned_to_the_intake() -> None:
    asked = {"summary": "s", "needs_clarification": True, "open_questions": []}
    question = {"question": "10% or 15%?", "kind": "deferred", "issue_quote": "10% or 15%"}
    ex = FakeExecutor([[("finish", asked)], [("finish", {**asked, "open_questions": [question]})]])
    outcome = await run_agent(ex, agent_run(agent="intake"))
    assert outcome.ok and outcome.output["open_questions"][0]["question"] == "10% or 15%?"
    assert any("open_questions is empty" in text for _, text in ex.appended)
    # under constrained decoding the answer is taken as it is (the orchestrator then proceeds without asking)
    forced = FakeExecutor([[("finish", asked)], [("finish", asked)], [("finish", asked)]])
    outcome = await run_agent(forced, agent_run(agent="intake"))
    assert outcome.ok and forced.forced == [False, False, True] and outcome.output["needs_clarification"]


async def test_text_only_answers_are_nudged_then_fail() -> None:
    ex = FakeExecutor(["thinking...", "still thinking", "hmm"])
    outcome = await run_agent(ex, agent_run())
    assert not outcome.ok and "stopped calling tools" in outcome.error


async def test_writes_advance_the_tree_and_steps_are_bounded() -> None:
    ex = FakeExecutor([[("replace_in_file", {})], [("replace_in_file", {})], [("replace_in_file", {})]])
    outcome = await run_agent(ex, agent_run(agent="implementation", max_steps=3))
    assert ex.trees == ["T0", "T0+"]  # the last step only accepts finish: no third edit
    # the edits are kept for validation even without a final report (found on the GPU runs)
    assert outcome.ok and outcome.tree == "T0++" and "step limit" in outcome.output["summary"]
    assert any("last step" in text for _, text in ex.appended)


async def test_step_limit_without_changes_fails() -> None:
    ex = FakeExecutor([[("read_file", {})], [("read_file", {})], [("read_file", {})]])
    ex.tool_call = _read_only  # type: ignore[method-assign]
    outcome = await run_agent(ex, agent_run(agent="implementation", max_steps=3))
    assert not outcome.ok and "no finish after 3 steps" in outcome.error
    reviewer = await run_agent(FakeExecutor([[("read_file", {})]] * 3), agent_run(agent="reviewer", max_steps=3))
    assert not reviewer.ok  # a reviewer's work is its verdict: no report, no result


async def test_calls_after_finish_are_skipped() -> None:
    ex = FakeExecutor([[("finish", {"verdict": "approve"}), ("read_file", {"path": "x"})]])
    outcome = await run_agent(ex, agent_run())
    assert outcome.ok and ex.tool_seqs == []
    assert any("finish was already called" in text for _, text in ex.appended)


async def _read_only(inp: ToolCallInput) -> ToolCallOutput:
    return ToolCallOutput(ok=True, content="contents")


async def test_last_step_only_offers_a_constrained_finish() -> None:
    # found on the development runs: agents reached their step limit without a valid report; the last step now
    # constrains the answer to the finish schema, and any other tool call is refused
    ex = FakeExecutor(
        [[("read_file", {})], [("read_file", {})], [("read_file", {}), ("finish", {"verdict": "approve"})]]
    )
    ex.tool_call = _read_only  # type: ignore[method-assign]
    outcome = await run_agent(ex, agent_run(max_steps=3))
    assert outcome.ok and outcome.output["verdict"] == "approve"
    assert ex.forced == [False, False, True]
    assert any("only accepts `finish`" in text for _, text in ex.appended)


async def test_two_rejected_finishes_constrain_the_next_answer() -> None:
    ex = FakeExecutor(
        [
            [("finish", {"verdict": "maybe"})],
            [("finish", {"verdict": "perhaps"})],
            [("finish", {"verdict": "request_changes"})],
        ]
    )
    outcome = await run_agent(ex, agent_run())
    assert outcome.ok and outcome.output["verdict"] == "request_changes"
    assert ex.forced == [False, False, True]
    assert any("rejected twice" in text for _, text in ex.appended)


async def test_the_agent_is_told_when_its_steps_run_out() -> None:
    ex = FakeExecutor([[("read_file", {})]] * 6 + [[("finish", {"verdict": "approve"})]])
    ex.tool_call = _read_only  # type: ignore[method-assign]
    outcome = await run_agent(ex, agent_run(max_steps=10))
    assert outcome.ok
    notes = [(seq, text) for seq, text in ex.appended if "steps left" in text]
    assert len(notes) == 1 and "5 steps left (of 10)" in notes[0][1]
    assert notes[0][0] == ex.llm_seqs[5] - 1  # right before the sixth model step


async def test_exec_tools_are_not_rerun_on_an_unchanged_checkpoint() -> None:
    # found on the development runs: agents ran the same tests and lint again and again without editing anything
    async def tools(inp: ToolCallInput) -> ToolCallOutput:
        ex.tools_run.append(inp.call.name)
        if inp.call.name == "replace_in_file":
            return ToolCallOutput(ok=True, content="edited", tree_out=f"{inp.tree}+", changed=True)
        return ToolCallOutput(ok=False, content="1 failed", sandbox_runs=1)

    run_tests = ("run_tests", {"selection": ["tests/test_a.py"]})
    ex = FakeExecutor(
        [
            [run_tests],
            [run_tests],
            [("run_tests", {"selection": ["tests/test_b.py"]})],
            [("replace_in_file", {"path": "app/a.py"})],
            [run_tests],
            [("finish", {"summary": "done"})],
        ]
    )
    ex.tool_call = tools  # type: ignore[method-assign]
    outcome = await run_agent(ex, agent_run(agent="implementation"))
    assert outcome.ok
    assert ex.tools_run == ["run_tests", "run_tests", "replace_in_file", "run_tests"]  # the 2nd call was not rerun
    reused = [text for _, text in ex.appended if text.startswith("(not run again")]
    assert len(reused) == 1 and "at step 1" in reused[0] and "1 failed" in reused[0]
    assert outcome.usage.tool_calls == 5 and outcome.usage.sandbox_runs == 3


async def test_a_repeated_failing_call_is_answered_without_running_it() -> None:
    # found on a local check: a small model sent the same failing edit 25 times in a row
    async def tools(inp: ToolCallInput) -> ToolCallOutput:
        ex.tools_run.append(inp.call.name)
        return ToolCallOutput(ok=False, content="`old` occurs 0 times in app/a.py, expected 1")

    edit = ("replace_in_file", {"path": "app/a.py", "old": "x", "new": "y"})
    ex = FakeExecutor([[edit], [edit], [edit], [("read_file", {"path": "app/a.py"})], [("finish", {"summary": "s"})]])
    ex.tool_call = tools  # type: ignore[method-assign]
    outcome = await run_agent(ex, agent_run(agent="implementation"))
    assert outcome.ok and ex.tools_run == ["replace_in_file", "read_file"]
    notes = [text for _, text in ex.appended if text.startswith("(not run again")]
    assert len(notes) == 2 and "change your approach" not in notes[0] and "change your approach" in notes[1]


async def test_a_call_repeated_again_and_again_ends_in_a_final_answer() -> None:
    # found on a local check: a 3B model sent the same successful lookup over 40 times in a row
    async def lookup_tool(inp: ToolCallInput) -> ToolCallOutput:
        ex.tools_run.append(inp.call.name)
        return ToolCallOutput(ok=True, content="app/models.py:73 class Coupon")

    lookup = ("find_symbol", {"name": "Coupon"})
    ex = FakeExecutor([[lookup]] * 6 + [[("finish", {"verdict": "approve", "summary": "s"})]])
    ex.tool_call = lookup_tool  # type: ignore[method-assign]
    outcome = await run_agent(ex, agent_run())
    assert outcome.ok and outcome.output["verdict"] == "approve"
    assert ex.tools_run == ["find_symbol"]  # the lookup ran once; the repeats were answered from the first result
    assert ex.forced == [False] * 6 + [True]  # after LOOP_LIMIT repeats the next step only offers finish
    notes = [text for _, text in ex.appended if text.startswith("(not run again")]
    assert "take the next step" not in notes[0] and "take the next step" in notes[1]
    assert any("same call 6 times" in text for _, text in ex.appended)


async def test_an_engineer_that_must_change_something_cannot_finish_first() -> None:
    # found on a local check: two of three engineers reported success after reading one file
    report = {"summary": "resolved", "files_changed": []}
    ex = FakeExecutor([[("finish", report)], [("replace_in_file", {"path": "app/a.py"})], [("finish", report)]])
    outcome = await run_agent(ex, agent_run(agent="candidate", require_change=True))
    assert outcome.ok and outcome.tree == "T0+"
    assert any("you have not changed any file yet" in text for _, text in ex.appended)
    # without the flag (a repair may find nothing to change) the same report is accepted at once
    plain = await run_agent(FakeExecutor([[("finish", report)]]), agent_run(agent="candidate"))
    assert plain.ok and plain.tree == "T0"
    # an engineer that keeps refusing is constrained after two rejections, and its answer is then taken as it is
    stubborn = FakeExecutor([[("finish", report)]] * 3)
    outcome = await run_agent(stubborn, agent_run(agent="candidate", require_change=True))
    assert outcome.ok and stubborn.forced == [False, False, True] and outcome.tree == "T0"
