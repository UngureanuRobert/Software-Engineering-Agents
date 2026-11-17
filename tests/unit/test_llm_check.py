"""engineering-agents llm check: a model that calls the tool correctly passes; one that only talks or garbles arguments fails."""

from __future__ import annotations

from engineering_agents.llm.check import check_provider
from engineering_agents.llm.fake import ScriptedProvider, respond
from engineering_agents.llm.types import LLMError, LLMRequest, LLMResponse, Provider


async def test_good_model_passes() -> None:
    call = respond("", [("read_file", {"path": "app/main.py", "start_line": 1})])
    results = await check_provider(ScriptedProvider({"check": [call, call]}))
    assert [r.ok for r in results] == [True, True]
    assert all(r.tool_call and r.arguments_ok for r in results)


async def test_chatty_or_wrong_model_fails() -> None:
    talk = respond("I would read app/main.py.")
    wrong = respond("", [("read_file", {"file": "main.py"})])
    results = await check_provider(ScriptedProvider({"check": [talk, wrong]}))
    assert [r.ok for r in results] == [False, False]
    assert results[0].answered and not results[0].tool_call
    assert results[1].tool_call and not results[1].arguments_ok


class Down(Provider):
    name = "down"

    async def complete(self, request: LLMRequest) -> LLMResponse:
        raise LLMError("connection refused", retryable=True)


async def test_unreachable_endpoint_is_reported() -> None:
    results = await check_provider(Down())
    assert all(not r.ok and "connection refused" in r.error for r in results)
    assert "FAIL" in results[0].line()
