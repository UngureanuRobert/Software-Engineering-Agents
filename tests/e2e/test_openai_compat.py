"""The self-hosted model path end to end, without a GPU: Software Engineering Agents talks to an OpenAI-compatible server (what Ollama and
vLLM expose on RunPod) through the real OpenAI SDK and HTTP layer; the server answers like a model would, playing the
scripted coupon scenario. The task must be resolved by the benchmark's hidden tests in both tool modes:
``native`` (function calling) and ``json`` (one JSON object per turn in the text, for models with weak tool calling).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from openai import AsyncOpenAI

from engineering_agents.agents.specs import AGENTS
from engineering_agents.config import Settings
from engineering_agents.domain.models import Mode
from engineering_agents.engine.local import LocalEngine
from engineering_agents.engine.runtime import build_runtime
from engineering_agents.evals.runner import BenchConfig, LocalDriver, run_benchmark
from engineering_agents.evals.scripted import coupon_repair_scenario
from engineering_agents.llm.openai_provider import OpenAICompatProvider
from engineering_agents.llm.types import LLMRequest, Message, ToolCall, ToolSchema
from engineering_agents.sandbox.local import LocalBackend

pytestmark = pytest.mark.slow


class FakeOpenAIServer:
    """POST /v1/chat/completions answered from a scripted scenario, as an Ollama-served model would answer."""

    def __init__(self, tool_mode: str) -> None:
        self.tool_mode = tool_mode
        self.scenario = coupon_repair_scenario()
        self.requests: list[dict[str, Any]] = []
        self.pending: dict[str, list[ToolCall]] = {}  # json mode: one call per turn, the rest on the next turns

    @staticmethod
    def agent_of(system: str) -> str:
        for name, agent in AGENTS.items():
            if system.startswith(agent.system):
                return name
        raise AssertionError(f"unknown system prompt: {system[:80]!r}")

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions"), request.url
        assert request.headers["authorization"] == "Bearer ollama"
        body = json.loads(request.content)
        self.requests.append(body)
        messages = body["messages"]
        agent = self.agent_of(messages[0]["content"])
        if self.pending.get(agent):
            calls, text = [self.pending[agent].pop(0)], ""
        else:
            reply = await self.scenario.complete(
                LLMRequest(
                    system=messages[0]["content"],
                    messages=[Message(role=m["role"], content=m.get("content") or "") for m in messages[1:]],
                    tools=[ToolSchema(**t["function"]) for t in body.get("tools", [])],
                    metadata={"agent": agent},
                )
            )
            calls, text = list(reply.tool_calls), reply.text
            if self.tool_mode == "json" and len(calls) > 1:
                self.pending[agent] = calls[1:]
                calls = calls[:1]
        message: dict[str, Any] = {"role": "assistant", "content": text or None}
        if calls and self.tool_mode == "native":
            message["tool_calls"] = [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": json.dumps(c.arguments)}}
                for c in calls
            ]
        elif calls:  # json mode: the call is the text, in a code fence as small models like to write it
            message["content"] = (
                "```json\n" + json.dumps({"tool": calls[0].name, "arguments": calls[0].arguments}) + "\n```"
            )
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": body["model"],
                "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if calls else "stop"}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 50, "total_tokens": 1050},
            },
        )


@pytest.mark.parametrize("tool_mode", ["native", "json"])
async def test_task_through_an_openai_compatible_server(tmp_path: Path, tool_mode: str) -> None:
    server = FakeOpenAIServer(tool_mode)
    provider = OpenAICompatProvider(
        base_url="http://runpod-tunnel.test/v1",
        api_key="ollama",
        model_strong="qwen3-coder:30b",
        tool_mode=tool_mode,
        reasoning_effort="none",
        gpu_cost_per_hour=2.0,
    )
    provider.client = AsyncOpenAI(
        base_url="http://runpod-tunnel.test/v1",
        api_key="ollama",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(server)),
    )
    settings = Settings(
        _env_file=None, data_dir=tmp_path / "data", sandbox_backend="local", llm_provider="openai_compat"
    )  # type: ignore[call-arg]
    rt = build_runtime(settings, provider=provider, sandbox=LocalBackend(allow=True))
    run = await run_benchmark(
        BenchConfig(suite="all", ids=["shopapi-coupon-max-redemptions"], mode=Mode.GRAPH, concurrency=1),
        driver=LocalDriver(LocalEngine(rt), poll_s=0.2),
        store=rt.store,
        sandbox=rt.sandbox,
        output=tmp_path / "run.json",
        progress=lambda _: None,
    )
    result = run.results[0]
    assert result.resolved, (result.outcome, result.outcome_reason, result.hidden_failing)
    assert result.repairs == 1

    # what went over the wire is what Ollama / vLLM expect
    first = server.requests[0]
    assert first["model"] == "qwen3-coder:30b" and first["reasoning_effort"] == "none"
    assert first["messages"][0]["role"] == "system"
    if tool_mode == "native":
        assert first["tool_choice"] == "auto" and {t["type"] for t in first["tools"]} == {"function"}
        tool_results = [m for r in server.requests for m in r["messages"] if m["role"] == "tool"]
        assert tool_results and all(m["tool_call_id"] for m in tool_results)
    else:
        assert "tools" not in first and "# Tools" in first["messages"][0]["content"]
        assert any("Result of " in m["content"] for r in server.requests for m in r["messages"] if m["role"] == "user")
    assert result.cost_usd > 0  # GPU time is priced
