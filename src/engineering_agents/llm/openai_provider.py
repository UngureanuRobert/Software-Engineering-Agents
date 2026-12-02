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
SCHEMA_REJECTED = {400, 404, 415, 422, 500, 501}  # how servers answer a response_format they cannot use


def parse_arguments(raw: Any, notes: list[str]) -> tuple[dict[str, Any], str]:
    if isinstance(raw, dict):
        return raw, ""
    if not isinstance(raw, str) or not raw.strip():
        return {}, ""
    text = raw.strip()
    try:  # valid JSON as it is first: a string value may itself contain a fenced code block
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        fenced = FENCE.search(text)
        if not fenced:
            return {}, f"arguments are not valid JSON: {exc.msg} at position {exc.pos}"
        notes.append("arguments wrapped in a code fence")
        try:
            value = json.loads(fenced.group(1))
        except json.JSONDecodeError as inner:
            return {}, f"arguments are not valid JSON: {inner.msg} at position {inner.pos}"
    if isinstance(value, str):  # encoded twice
        notes.append("arguments were a JSON string containing JSON")
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return {}, "arguments are a string, not an object"
    if not isinstance(value, dict):
        return {}, "arguments must be a JSON object"
    return value, ""


def _is_json(text: str) -> bool:
    try:
        json.loads(text)
    except json.JSONDecodeError:
        return False
    return True


def calls_from_text(text: str, tool_names: set[str], notes: list[str]) -> tuple[list[ToolCall], str]:
    """Tool calls written into the message text (``<tool_call>`` tags or a bare JSON object)."""
    candidates = TOOL_TAG.findall(text)
    if candidates:
        notes.append("tool call found inside <tool_call> tags in the text")
    else:
        stripped = text.strip()
        if stripped.startswith("{") and stripped.endswith("}") and _is_json(stripped):
            candidates = [stripped]  # one whole object, even if a string inside it contains a code fence
        else:
            candidates = FENCE.findall(text)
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


def require_all(schema: Any) -> Any:
    """The schema with every property of every object required, for constrained decoding. Pydantic leaves fields
    with defaults optional, and under constraint a weak model takes the shortest way out: on a local check a 3B model
    answered a forced plan with no subtasks at all. Required keys may still hold empty lists, "" or null where the
    type allows; the answer is validated against the real model afterwards."""
    if not isinstance(schema, dict):
        return schema
    out = dict(schema)
    for key in ("items", "additionalProperties", "not", "contains"):  # a sub-schema
        if isinstance(out.get(key), dict):
            out[key] = require_all(out[key])
    for key in ("anyOf", "oneOf", "allOf", "prefixItems"):  # a list of sub-schemas
        if isinstance(out.get(key), list):
            out[key] = [require_all(item) for item in out[key]]
    for key in ("properties", "$defs", "definitions"):  # names -> sub-schemas (a field may be called anything)
        if isinstance(out.get(key), dict):
            out[key] = {name: require_all(item) for name, item in out[key].items()}
    if out.get("properties"):
        out["required"] = list(out["properties"])
    return out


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
                    if m.tool_calls:  # every call: each has a result message after this one
                        calls = (json.dumps({"tool": tc.name, "arguments": tc.arguments}) for tc in m.tool_calls)
                        out.append({"role": "assistant", "content": "\n".join(calls)})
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
        if request.response_schema is not None:
            return await self._structured(request)
        try:
            return await self._complete(request, self.tool_mode)
        except LLMError as exc:
            # Ollama parses native tool calls server-side; when the model writes a malformed call the server
            # answers 500 ("XML syntax error ..."), and the same request fails the same way again. One retry
            # through the JSON protocol (the call travels as text and is parsed here) gets past it.
            if self.tool_mode == "native" and request.tools and TOOL_PARSE_FAILURE.search(str(exc)):
                response = await self._complete(request, "json")
                response.notes.append("the server could not parse a native tool call; this step used the JSON protocol")
                return response
            raise

    async def _structured(self, request: LLMRequest) -> LLMResponse:
        """The final answer under constrained decoding: the server only lets the model write JSON that matches the
        schema (Ollama and vLLM support ``response_format`` with a JSON schema). Used when an agent must finish: a
        local model that keeps sending a field in the wrong shape cannot do it here. A server that rejects the
        option gets the schema in the prompt instead."""
        schema = require_all(request.response_schema or {})
        system = (
            request.system
            + "\n\n# Final answer\nAnswer with one JSON object that matches this JSON schema, and nothing else:\n"
            + json.dumps(schema, separators=(",", ":"))
        )
        response_format = {"type": "json_schema", "json_schema": {"name": "finish", "schema": schema}}
        try:
            response = await self._complete(request, "json", system=system, response_format=response_format)
        except LLMError as exc:
            if exc.status not in SCHEMA_REJECTED:  # the server was reached and could not use the schema
                raise
            response = await self._complete(request, "json", system=system)
            response.notes.append("the server rejected response_format; the schema was given in the prompt only")
        notes = response.notes
        arguments, error = parse_arguments(response.text, notes)
        if not response.text.strip():  # parse_arguments reads "" as {}, which models with all-default fields accept
            error = "the model returned an empty answer"
        if response.tool_calls and response.tool_calls[0].name == "finish" and not response.tool_calls[0].parse_error:
            arguments, error = response.tool_calls[0].arguments, ""  # wrapped as {"tool": "finish", ...}
        response.tool_calls = [
            ToolCall(id=f"call_{uuid.uuid4().hex[:12]}", name="finish", arguments=arguments, parse_error=error)
        ]
        response.text = ""
        notes.append("structured final answer (constrained to the finish schema)")
        return response

    async def _complete(
        self,
        request: LLMRequest,
        mode: str,
        *,
        system: str | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> LLMResponse:
        sdk = self._sdk
        model = self.model_for(request)
        if system is None:
            system = request.system + (json_protocol(request.tools) if mode == "json" and request.tools else "")
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": self.convert(system, request.messages, mode),
            "max_tokens": request.max_tokens,
            "temperature": self.temperature if request.temperature is None else request.temperature,
        }
        if request.seed is not None:
            kwargs["seed"] = request.seed
        if response_format is not None:
            kwargs["response_format"] = response_format
        if mode == "native" and request.tools and response_format is None:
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
            status = getattr(exc, "status_code", None)
            raise LLMError(f"openai_compat: {type(exc).__name__}: {exc}", retryable=True, status=status) from exc
        except sdk.APIStatusError as exc:
            raise LLMError(
                f"openai_compat: HTTP {exc.status_code}: {exc.message}",
                retryable=exc.status_code >= 500,
                status=exc.status_code,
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
