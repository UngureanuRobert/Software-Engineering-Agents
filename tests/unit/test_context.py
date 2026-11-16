"""Requests are shortened to fit the model's window without losing the task, the recent exchanges or the pairing
of tool calls and results."""

from __future__ import annotations

from engineering_agents.agents.context import KEEP_RECENT, estimate_tokens, fit_context
from engineering_agents.config import Settings
from engineering_agents.llm.types import Message, ToolCall


def transcript(n_tools: int, size: int) -> list[Message]:
    messages = [Message(role="user", content="TASK: fix the coupon limit. " + "x" * 2000)]
    for i in range(n_tools):
        messages.append(Message(role="assistant", tool_calls=[ToolCall(id=f"c{i}", name="read_file", arguments={})]))
        messages.append(Message(role="tool", tool_call_id=f"c{i}", name="read_file", content=f"file {i} " + "y" * size))
    return messages


def test_small_requests_are_untouched() -> None:
    messages = transcript(3, 500)
    out, shortened = fit_context(messages, 100_000)
    assert shortened == 0 and out == messages


def test_old_tool_outputs_are_shortened_first() -> None:
    messages = transcript(20, 20_000)
    budget = 40_000
    assert estimate_tokens(messages) > budget
    out, shortened = fit_context(messages, budget)
    assert estimate_tokens(out) <= budget and shortened > 0
    assert len(out) == len(messages)
    assert [m.role for m in out] == [m.role for m in messages]
    assert [m.tool_call_id for m in out] == [m.tool_call_id for m in messages]
    assert out[0] == messages[0]  # the task
    assert out[-KEEP_RECENT:] == messages[-KEEP_RECENT:]  # the latest exchanges
    assert "elided to fit the context window" in out[2].content and out[2].content.startswith("file 0 ")
    # deterministic: the same transcript compacts the same way (retries and replays send identical requests)
    assert fit_context(messages, budget) == (out, shortened)


def test_budget_follows_the_window() -> None:
    local = Settings(_env_file=None, llm_provider="openai_compat")  # type: ignore[call-arg]
    wide = Settings(_env_file=None, llm_context_tokens=200_000)  # type: ignore[call-arg]
    assert local.context_budget() == 65_536 - local.llm_max_output_tokens - 2_000
    assert wide.context_budget() > 150_000
    assert Settings(_env_file=None, llm_context_tokens=32_768).context_budget() < 32_768  # type: ignore[call-arg]
