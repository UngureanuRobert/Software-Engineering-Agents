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


async def test_server_side_tool_parse_failure_falls_back_to_the_json_protocol() -> None:
    # found on the GPU runs: Ollama answered 500 "XML syntax error ..." when the model wrote a malformed native tool
    # call, and retrying the same request failed the same way
    import json as _json

    import httpx
    from openai import AsyncOpenAI

    from engineering_agents.llm.openai_provider import OpenAICompatProvider
    from engineering_agents.llm.types import LLMRequest, Message, ToolSchema

    seen: list[dict] = []

    def server(request: httpx.Request) -> httpx.Response:
        body = _json.loads(request.content)
        seen.append(body)
        if "tools" in body:
            return httpx.Response(
                500,
                json={"error": {"message": "XML syntax error on line 3: element <function> closed by </parameter>"}},
            )
        call = _json.dumps({"tool": "read_file", "arguments": {"path": "app/a.py"}})
        message = {"role": "assistant", "content": call}
        return httpx.Response(
            200,
            json={
                "id": "x",
                "object": "chat.completion",
                "created": 0,
                "model": body["model"],
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    provider = OpenAICompatProvider(base_url="http://ollama.test/v1", model_strong="qwen3-coder:30b")
    provider.client = AsyncOpenAI(
        base_url="http://ollama.test/v1",
        api_key="x",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(server)),
    )
    tool = ToolSchema(
        name="read_file", description="read", parameters={"type": "object", "properties": {"path": {"type": "string"}}}
    )
    response = await provider.complete(
        LLMRequest(system="s", messages=[Message(role="user", content="go")], tools=[tool])
    )
    assert [c.name for c in response.tool_calls] == ["read_file"] and response.tool_calls[0].arguments == {
        "path": "app/a.py"
    }
    assert "JSON protocol" in " ".join(response.notes)
    assert "tools" in seen[0] and "tools" not in seen[-1] and "# Tools" in seen[-1]["messages"][0]["content"]


def _openai_provider(server):  # type: ignore[no-untyped-def]
    import httpx
    from openai import AsyncOpenAI

    from engineering_agents.llm.openai_provider import OpenAICompatProvider

    provider = OpenAICompatProvider(base_url="http://ollama.test/v1", model_strong="qwen3-coder:30b")
    provider.client = AsyncOpenAI(
        base_url="http://ollama.test/v1",
        api_key="x",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(server)),
    )
    return provider


def _chat_reply(body: dict, content: str):  # type: ignore[no-untyped-def]
    import httpx

    return httpx.Response(
        200,
        json={
            "id": "x",
            "object": "chat.completion",
            "created": 0,
            "model": body["model"],
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        },
    )


FINISH_SCHEMA = {
    "type": "object",
    "properties": {"summary": {"type": "string"}, "criteria": {"type": "array", "items": {"type": "object"}}},
    "required": ["summary", "criteria"],
}


def _final_request():  # type: ignore[no-untyped-def]
    from engineering_agents.llm.types import LLMRequest, Message, ToolCall, ToolSchema

    history = [
        Message(role="user", content="issue"),
        Message(role="assistant", tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.py"})]),
        Message(role="tool", tool_call_id="c1", name="read_file", content="def f(): ..."),
    ]
    return LLMRequest(
        system="You are the Intake agent.",
        messages=history,
        tools=[ToolSchema(name="finish", description="Submit.", parameters=FINISH_SCHEMA)],
        response_schema=FINISH_SCHEMA,
    )


async def test_structured_final_answer_uses_constrained_decoding() -> None:
    # found on the development runs: a local model sent a list of objects as Markdown text in every finish call until
    # the step limit; under constrained decoding the server only lets it write JSON of the finish schema
    import json as _json

    seen: list[dict] = []

    def server(request):  # type: ignore[no-untyped-def]
        body = _json.loads(request.content)
        seen.append(body)
        return _chat_reply(body, '{"summary": "s", "criteria": [{"id": "AC1", "text": "t"}]}')

    response = await _openai_provider(server).complete(_final_request())
    assert [c.name for c in response.tool_calls] == ["finish"] and not response.tool_calls[0].parse_error
    assert response.tool_calls[0].arguments["criteria"] == [{"id": "AC1", "text": "t"}]
    body = seen[0]
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["schema"] == FINISH_SCHEMA
    assert "tools" not in body and "matches this JSON schema" in body["messages"][0]["content"]
    # the history travels as text (no tool-role messages without tools)
    assert {m["role"] for m in body["messages"]} <= {"system", "user", "assistant"}


async def test_structured_answer_without_server_support_falls_back_to_the_prompt() -> None:
    import json as _json

    import httpx

    seen: list[dict] = []

    def server(request):  # type: ignore[no-untyped-def]
        body = _json.loads(request.content)
        seen.append(body)
        if "response_format" in body:
            return httpx.Response(400, json={"error": {"message": "response_format is not supported"}})
        return _chat_reply(body, '```json\n{"summary": "s", "criteria": []}\n```')

    response = await _openai_provider(server).complete(_final_request())
    assert response.tool_calls[0].arguments == {"summary": "s", "criteria": []}
    assert "response_format" in seen[0] and "response_format" not in seen[1]
    assert any("schema was given in the prompt" in n for n in response.notes)


async def test_unparseable_structured_answer_is_reported_to_the_model() -> None:
    def server(request):  # type: ignore[no-untyped-def]
        import json as _json

        return _chat_reply(_json.loads(request.content), "Here are the criteria: AC1 ...")

    response = await _openai_provider(server).complete(_final_request())
    assert response.tool_calls[0].name == "finish" and response.tool_calls[0].parse_error


async def test_limited_provider_caps_calls_in_flight() -> None:
    import asyncio

    from engineering_agents.llm.limit import LimitedProvider
    from engineering_agents.llm.types import LLMRequest, LLMResponse, Message, Provider

    class Slow(Provider):
        name = "slow"

        def __init__(self) -> None:
            self.active = 0
            self.peak = 0

        async def complete(self, request: LLMRequest) -> LLMResponse:
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0.01)
            self.active -= 1
            return LLMResponse(text="ok")

    inner = Slow()
    limited = LimitedProvider(inner, 2)
    request = LLMRequest(system="s", messages=[Message(role="user", content="x")])
    results = await asyncio.gather(*(limited.complete(request) for _ in range(7)))
    assert len(results) == 7 and inner.peak == 2 and limited.name == "slow"


def test_factory_wraps_the_provider_when_a_limit_is_set(tmp_path: Path) -> None:
    from engineering_agents.config import Settings
    from engineering_agents.llm.factory import make_provider
    from engineering_agents.llm.limit import LimitedProvider

    settings = Settings(_env_file=None, llm_provider="fake", llm_max_concurrency=6)  # type: ignore[call-arg]
    provider = make_provider(settings)
    assert isinstance(provider, LimitedProvider) and provider.limit == 6
    assert not isinstance(make_provider(Settings(_env_file=None, llm_provider="fake")), LimitedProvider)  # type: ignore[call-arg]


def test_constrained_answers_require_every_field() -> None:
    # found on a local check: under constraint a 3B model answered a forced plan without any subtask (the field has a
    # default, so the schema let it leave it out)
    from engineering_agents.agents.loop import finish_schema
    from engineering_agents.domain.models import Plan
    from engineering_agents.llm.openai_provider import require_all

    schema = require_all(finish_schema(Plan))
    assert "subtasks" in schema["required"]
    subtask = schema["$defs"]["Subtask"]
    assert set(subtask["required"]) == set(subtask["properties"])
    assert finish_schema(Plan).get("required", []) != schema["required"]  # the model's own schema is unchanged


async def test_a_sampled_step_sends_its_temperature_and_seed() -> None:
    # ensemble mode: the first engineer runs at the configured temperature, the others sample, each step reproducibly
    import json as _json

    from engineering_agents.llm.types import LLMRequest, Message

    seen: list[dict] = []

    def server(request):  # type: ignore[no-untyped-def]
        body = _json.loads(request.content)
        seen.append(body)
        return _chat_reply(body, "done")

    provider = _openai_provider(server)
    await provider.complete(LLMRequest(system="s", messages=[Message(role="user", content="u")]))
    await provider.complete(
        LLMRequest(system="s", messages=[Message(role="user", content="u")], temperature=0.7, seed=1234)
    )
    assert seen[0]["temperature"] == 0.0 and "seed" not in seen[0]
    assert seen[1]["temperature"] == 0.7 and seen[1]["seed"] == 1234


async def test_the_step_activity_derives_a_stable_seed_for_sampled_steps(tmp_path: Path) -> None:
    from engineering_agents.config import Settings
    from engineering_agents.engine.activities import Activities
    from engineering_agents.engine.protocol import LLMStepInput, TranscriptStart
    from engineering_agents.engine.runtime import build_runtime
    from engineering_agents.llm.fake import ScriptedProvider, finish
    from engineering_agents.llm.types import Message
    from engineering_agents.sandbox.local import LocalBackend

    provider = ScriptedProvider(default=finish(summary="s"))
    settings = Settings(data_dir=tmp_path, sandbox_backend="local")
    acts = Activities(build_runtime(settings, provider=provider, sandbox=LocalBackend(allow=True)))
    for node, temperature in (("N1", None), ("N2", 0.7), ("N3", 0.7)):
        transcript = f"t/{node}"
        await acts.transcript_start(
            TranscriptStart(transcript_id=transcript, messages=[Message(role="user", content="u")])
        )
        await acts.llm_step(
            LLMStepInput(
                task_id="t",
                node_id=node,
                agent="candidate",
                transcript_id=transcript,
                seq=1,
                tools=[],
                finish_schema={"type": "object"},
                finish_description="d",
                temperature=temperature,
            )
        )
    greedy, first, second = provider.calls
    assert greedy.temperature is None and greedy.seed is None
    assert first.temperature == second.temperature == 0.7
    assert first.seed is not None and second.seed is not None and first.seed != second.seed
