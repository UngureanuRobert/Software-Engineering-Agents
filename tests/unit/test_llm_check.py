"""engineering-agents llm check: a model that calls the tool correctly and gives a structured final answer passes;
one that only talks, garbles arguments or breaks the answer's schema fails."""

from __future__ import annotations

from engineering_agents.llm.check import check_provider
from engineering_agents.llm.fake import ScriptedProvider, finish, respond
from engineering_agents.llm.types import LLMError, LLMRequest, LLMResponse, Provider

CALL = respond("", [("read_file", {"path": "app/main.py", "start_line": 1})])
ANSWER = finish(summary="buckets", criteria=[{"id": "AC1", "text": "default (30, 60, 90)"}])


async def test_good_model_passes() -> None:
    provider = ScriptedProvider({"check": [CALL, ANSWER, CALL, ANSWER]})
    results = await check_provider(provider)
    assert [r.ok for r in results] == [True, True]
    assert all(r.tool_call and r.arguments_ok and r.structured_ok for r in results)
    structured = [c for c in provider.calls if c.response_schema is not None]
    assert len(structured) == 2 and [t.name for t in structured[0].tools] == ["finish"]


async def test_chatty_or_wrong_model_fails() -> None:
    talk = respond("I would read app/main.py.")
    wrong = respond("", [("read_file", {"file": "main.py"})])
    results = await check_provider(ScriptedProvider({"check": [talk, ANSWER, wrong, ANSWER]}))
    assert [r.ok for r in results] == [False, False]
    assert results[0].answered and not results[0].tool_call
    assert results[1].tool_call and not results[1].arguments_ok


async def test_answer_breaking_the_schema_fails() -> None:
    # the shape that failed on the GPU runs: a list of objects sent as one string
    as_text = finish(summary="buckets", criteria="- [AC1] default (30, 60, 90)")
    results = await check_provider(ScriptedProvider({"check": [CALL, as_text, CALL, ANSWER]}))
    assert [r.ok for r in results] == [False, True]
    assert not results[0].structured_ok and any("schema" in n for n in results[0].notes)


class Down(Provider):
    name = "down"

    async def complete(self, request: LLMRequest) -> LLMResponse:
        raise LLMError("connection refused", retryable=True)


async def test_unreachable_endpoint_is_reported() -> None:
    results = await check_provider(Down())
    assert all(not r.ok and "connection refused" in r.error for r in results)
    assert "FAIL" in results[0].line()
