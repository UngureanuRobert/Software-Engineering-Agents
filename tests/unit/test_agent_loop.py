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

    async def llm_step(self, inp: LLMStepInput) -> LLMStepOutput:
        self.llm_seqs.append(inp.seq)
        step = self.steps.pop(0) if self.steps else "nothing"
        usage = Usage(llm_calls=1, input_tokens=10, output_tokens=5)
        if isinstance(step, str):
            return LLMStepOutput(text=step, usage=usage)
        calls = [ToolCall(id=f"c{inp.seq}-{i}", name=n, arguments=a) for i, (n, a) in enumerate(step)]
        return LLMStepOutput(tool_calls=calls, usage=usage)

    async def tool_call(self, inp: ToolCallInput) -> ToolCallOutput:
        self.tool_seqs.append(inp.seq)
        self.trees.append(inp.tree)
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


async def test_text_only_answers_are_nudged_then_fail() -> None:
    ex = FakeExecutor(["thinking...", "still thinking", "hmm"])
    outcome = await run_agent(ex, agent_run())
    assert not outcome.ok and "stopped calling tools" in outcome.error


async def test_writes_advance_the_tree_and_steps_are_bounded() -> None:
    ex = FakeExecutor([[("replace_in_file", {})], [("replace_in_file", {})], [("replace_in_file", {})]])
    outcome = await run_agent(ex, agent_run(agent="implementation", max_steps=3))
    assert ex.trees == ["T0", "T0+", "T0++"]
    # the edits are kept for validation even without a final report (found on the GPU runs)
    assert outcome.ok and outcome.tree == "T0+++" and "step limit" in outcome.output["summary"]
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
