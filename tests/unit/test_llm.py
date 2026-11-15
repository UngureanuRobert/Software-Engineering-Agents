from __future__ import annotations

from pathlib import Path

import pytest

from engineering_agents.llm.cassette import RecordingProvider, ReplayProvider
from engineering_agents.llm.fake import ScriptedProvider, finish, respond
from engineering_agents.llm.openai_provider import OpenAICompatProvider, calls_from_text, parse_arguments
from engineering_agents.llm.pricing import PRICES, gpu_cost, token_cost
from engineering_agents.llm.types import LLMError, LLMRequest, LLMUsage, Message, ToolCall, ToolSchema


def test_argument_normalisation() -> None:
    notes: list[str] = []
    assert parse_arguments('{"a": 1}', notes) == ({"a": 1}, "")
    assert parse_arguments('```json\n{"a": 2}\n```', notes)[0] == {"a": 2}
    assert parse_arguments('"{\\"a\\": 3}"', notes)[0] == {"a": 3}
    assert parse_arguments("[1, 2]", notes)[1] == "arguments must be a JSON object"
    assert "not valid JSON" in parse_arguments("{oops", notes)[1]
    assert len(notes) == 2


def test_tool_calls_written_in_text() -> None:
    notes: list[str] = []
    text = 'I will read it.\n<tool_call>{"name": "read_file", "arguments": {"path": "a.py"}}</tool_call>'
    calls, rest = calls_from_text(text, {"read_file"}, notes)
    assert [(c.name, c.arguments) for c in calls] == [("read_file", {"path": "a.py"})]
    assert rest == "I will read it."
    calls, _ = calls_from_text('{"tool": "finish", "arguments": {"verdict": "approve"}}', {"finish"}, notes)
    assert calls[0].name == "finish"
    assert calls_from_text('{"tool": "rm_rf", "arguments": {}}', {"finish"}, notes)[0] == []


def test_openai_json_mode_conversion() -> None:
    provider = OpenAICompatProvider(base_url="http://localhost:1/v1", tool_mode="json")
    messages = provider.convert(
        "sys",
        [
            Message(role="user", content="hi"),
            Message(role="assistant", tool_calls=[ToolCall(id="1", name="read_file", arguments={"path": "a"})]),
            Message(role="tool", tool_call_id="1", name="read_file", content="text"),
        ],
    )
    assert messages[0] == {"role": "system", "content": "sys"}
    assert messages[2]["content"] == '{"tool": "read_file", "arguments": {"path": "a"}}'
    assert messages[3]["role"] == "user" and "Result of read_file" in messages[3]["content"]


async def test_scripted_provider_and_cassettes(tmp_path: Path) -> None:
    provider = ScriptedProvider({"reviewer": [respond("", [("read_file", {"path": "a"})]), finish(verdict="approve")]})
    request = LLMRequest(
        system="s",
        messages=[Message(role="user", content="u")],
        tools=[ToolSchema(name="read_file", description="", parameters={"type": "object"})],
        metadata={"agent": "reviewer", "task": "t", "node": "n"},
    )
    recorder = RecordingProvider(provider, tmp_path)
    first = await recorder.complete(request)
    second = await recorder.complete(request)
    assert first.tool_calls[0].name == "read_file" and second.tool_calls[0].name == "finish"
    with pytest.raises(LLMError):
        await provider.complete(request)
    replay = ReplayProvider(tmp_path)
    assert (await replay.complete(request)).tool_calls[0].name == "read_file"
    changed = request.model_copy(update={"system": "different"})
    assert (await replay.complete(changed)).tool_calls[0].name == "finish"
    assert replay.divergences


def test_pricing(monkeypatch: pytest.MonkeyPatch) -> None:
    usage = LLMUsage(input_tokens=1_000_000, output_tokens=100_000, cache_read_tokens=1_000_000)
    monkeypatch.setitem(PRICES, "hosted-model", (4.0, 20.0, 0.20, 5.0))
    assert token_cost("hosted-model", usage) == pytest.approx(4.0 + 2.0 + 0.2)
    assert token_cost("qwen3.5:27b", usage) == 0.0
    assert gpu_cost(3600, 0.79) == pytest.approx(0.79)
