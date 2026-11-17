"""OpenAI-compatible chat completions: Ollama or vLLM (e.g. on a rented RunPod GPU), Azure OpenAI, OpenAI.

Two tool modes. ``native`` uses the API's function calling. ``json`` is for models whose function calling is weak: the
tool catalogue goes into the system prompt and the model answers with one JSON object per turn. In both modes the
output of small models is normalised when its meaning is unambiguous (code fences around JSON, ``<tool_call>`` tags
in the text, arguments encoded twice), and every normalisation is recorded in the response notes.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any

from engineering_agents.llm.pricing import gpu_cost
from engineering_agents.llm.types import LLMError, LLMRequest, LLMResponse, LLMUsage, Message, Provider, ToolCall

TOOL_TAG = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.DOTALL)
FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)
THINK = re.compile(r"<think>.*?</think>", re.DOTALL)
TOOL_PARSE_FAILURE = re.compile(r"(?i)xml syntax error|error parsing tool call|failed to parse tool|tool call.*parse")


def parse_arguments(raw: Any, notes: list[str]) -> tuple[dict[str, Any], str]:
    if isinstance(raw, dict):
        return raw, ""
    if not isinstance(raw, str) or not raw.strip():
        return {}, ""
    text = raw.strip()
    fenced = FENCE.search(text)
    if fenced:
        notes.append("arguments wrapped in a code fence")
        text = fenced.group(1)
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        return {}, f"arguments are not valid JSON: {exc.msg} at position {exc.pos}"
    if isinstance(value, str):  # encoded twice
        notes.append("arguments were a JSON string containing JSON")
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return {}, "arguments are a string, not an object"
    if not isinstance(value, dict):
        return {}, "arguments must be a JSON object"
    return value, ""


def calls_from_text(text: str, tool_names: set[str], notes: list[str]) -> tuple[list[ToolCall], str]:
    """Tool calls written into the message text (``<tool_call>`` tags or a bare JSON object)."""
    candidates = TOOL_TAG.findall(text)
    if candidates:
        notes.append("tool call found inside <tool_call> tags in the text")
    else:
        fenced = FENCE.findall(text)
        stripped = text.strip()
        if fenced:
            candidates = fenced
        elif stripped.startswith("{") and stripped.endswith("}"):
            candidates = [stripped]
    calls = []
    for candidate in candidates:
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        name = obj.get("name") or obj.get("tool")
        args = obj.get("arguments", obj.get("parameters", obj.get("input", {})))
        if isinstance(name, str) and name in tool_names:
            parsed, error = parse_arguments(args, notes)
            calls.append(ToolCall(id=f"call_{uuid.uuid4().hex[:12]}", name=name, arguments=parsed, parse_error=error))
    remaining = TOOL_TAG.sub("", text).strip() if calls else text
    return calls, remaining


def json_protocol(tools: list[Any]) -> str:
    lines = [
        "\n\n# Tools",
        "You act by calling tools. Reply with exactly one JSON object and nothing else:",
        '{"tool": "<tool name>", "arguments": {...}}',
        "Available tools (name, description, JSON schema of the arguments):",
    ]
    for t in tools:
        lines.append(f"- {t.name}: {t.description}\n  {json.dumps(t.parameters, separators=(',', ':'))}")
    return "\n".join(lines)


class OpenAICompatProvider(Provider):
    name = "openai_compat"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str = "none",
        model_strong: str = "qwen3.5:27b",
        model_fast: str = "",
        tool_mode: str = "native",
        reasoning_effort: str = "",
        temperature: float = 0.0,
        timeout_s: float = 300.0,
        gpu_cost_per_hour: float = 0.0,
    ) -> None:
        import openai
        from openai import AsyncOpenAI

        self._sdk = openai
        self.client = AsyncOpenAI(base_url=base_url, api_key=api_key or "none", timeout=timeout_s, max_retries=2)
        self.model_strong = model_strong
        self.model_fast = model_fast or model_strong
        self.tool_mode = tool_mode
        self.reasoning_effort = reasoning_effort
        self.temperature = temperature
        self.gpu_cost_per_hour = gpu_cost_per_hour

    def model_for(self, request: LLMRequest) -> str:
        return request.model or (self.model_strong if request.role == "strong" else self.model_fast)

    def convert(self, system: str, messages: list[Message], mode: str | None = None) -> list[dict[str, Any]]:
        mode = mode or self.tool_mode
        out: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for m in messages:
            if m.role == "assistant":
                if mode == "json":
                    if m.tool_calls:
                        tc = m.tool_calls[0]
                        out.append(
                            {"role": "assistant", "content": json.dumps({"tool": tc.name, "arguments": tc.arguments})}
                        )
                    else:
                        out.append({"role": "assistant", "content": m.content or ""})
                    continue
                entry: dict[str, Any] = {"role": "assistant", "content": m.content or None}
                if m.tool_calls:
                    entry["tool_calls"] = [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
                        }
                        for tc in m.tool_calls
                    ]
                out.append(entry)
            elif m.role == "tool":
                if mode == "json":
                    out.append({"role": "user", "content": f"Result of {m.name or 'the tool'}:\n{m.content}"})
                else:
                    out.append({"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content or "(empty)"})
            elif m.role == "system":
                out.append({"role": "user", "content": f"[orchestrator] {m.content}"})
            else:
                out.append({"role": "user", "content": m.content})
        return out

    async def complete(self, request: LLMRequest) -> LLMResponse:
        try:
            return await self._complete(request, self.tool_mode)
        except LLMError as exc:
            # Ollama parses native tool calls server-side; when the model writes a malformed call the server
            # answers 500 ("XML syntax error ..."), and the same request fails the same way again. One retry
            # through the JSON protocol (the call travels as text and Software Engineering Agents parses it) gets past it.
            if self.tool_mode == "native" and request.tools and TOOL_PARSE_FAILURE.search(str(exc)):
                response = await self._complete(request, "json")
                response.notes.append("the server could not parse a native tool call; this step used the JSON protocol")
                return response
            raise

    async def _complete(self, request: LLMRequest, mode: str) -> LLMResponse:
        sdk = self._sdk
        model = self.model_for(request)
        system = request.system + (json_protocol(request.tools) if mode == "json" and request.tools else "")
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": self.convert(system, request.messages, mode),
            "max_tokens": request.max_tokens,
            "temperature": self.temperature,
        }
        if mode == "native" and request.tools:
            kwargs["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
                }
                for t in request.tools
            ]
            kwargs["tool_choice"] = "auto"
        if self.reasoning_effort:
            # "none" turns thinking off on local reasoning models served by Ollama (Qwen 3.5)
            kwargs["reasoning_effort"] = self.reasoning_effort
        started = time.monotonic()
        try:
            response = await self.client.chat.completions.create(**kwargs)
        except (sdk.RateLimitError, sdk.APIConnectionError, sdk.APITimeoutError, sdk.InternalServerError) as exc:
            raise LLMError(f"openai_compat: {type(exc).__name__}: {exc}", retryable=True) from exc
        except sdk.APIStatusError as exc:
            raise LLMError(
                f"openai_compat: HTTP {exc.status_code}: {exc.message}", retryable=exc.status_code >= 500
            ) from exc
        latency = time.monotonic() - started
        if not response.choices:
            raise LLMError("openai_compat: empty response", retryable=True)
        choice = response.choices[0]
        message = choice.message
        notes: list[str] = []
        text = message.content or ""
        if "<think>" in text:
            text = THINK.sub("", text).strip()
            notes.append("removed <think> block from the answer")
        calls: list[ToolCall] = []
        for tc in message.tool_calls or []:
            fn = getattr(tc, "function", None)
            if fn is None:
                continue
            arguments, error = parse_arguments(fn.arguments, notes)
            calls.append(
                ToolCall(
                    id=tc.id or f"call_{uuid.uuid4().hex[:12]}", name=fn.name, arguments=arguments, parse_error=error
                )
            )
        if not calls and request.tools:
            calls, text = calls_from_text(text, {t.name for t in request.tools}, notes)
            if mode == "json":
                calls = calls[:1]
        usage = LLMUsage(
            input_tokens=getattr(response.usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(response.usage, "completion_tokens", 0) or 0,
        )
        return LLMResponse(
            text=text.strip(),
            tool_calls=calls,
            usage=usage,
            stop_reason=choice.finish_reason or "",
            model=response.model or model,
            provider=self.name,
            latency_s=round(latency, 3),
            cost_usd=gpu_cost(latency, self.gpu_cost_per_hour),
            notes=notes,
        )
