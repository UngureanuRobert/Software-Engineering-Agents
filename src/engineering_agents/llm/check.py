"""A one-minute check of the configured model endpoint before a benchmark run: it answers, it calls a tool with
valid arguments (natively, or through the JSON protocol), it gives a structured final answer that matches a nested
schema (the forced ``finish``), and how fast it is."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from pydantic import BaseModel, ValidationError

from engineering_agents.llm.types import LLMError, LLMRequest, Message, Provider, ToolSchema


class _Criterion(BaseModel):
    id: str
    text: str


class _Answer(BaseModel):
    summary: str
    criteria: list[_Criterion]


ANSWER_SCHEMA = {k: v for k, v in _Answer.model_json_schema().items() if k != "title"}

PROBE_TOOL = ToolSchema(
    name="read_file",
    description="Read a file of the repository.",
    parameters={
        "type": "object",
        "properties": {"path": {"type": "string"}, "start_line": {"type": "integer"}},
        "required": ["path"],
    },
)


@dataclass
class CheckResult:
    role: str
    model: str = ""
    ok: bool = False
    answered: bool = False
    tool_call: bool = False
    arguments_ok: bool = False
    structured_ok: bool = False
    latency_s: float = 0.0
    output_tokens_per_s: float = 0.0
    notes: list[str] = field(default_factory=list)
    error: str = ""

    def line(self) -> str:
        if self.error:
            return f"{self.role:6} FAIL  {self.error}"
        verdict = "OK  " if self.ok else "FAIL"
        speed = f"{self.output_tokens_per_s:.0f} tok/s" if self.output_tokens_per_s else "-"
        extra = f"  notes: {'; '.join(self.notes)}" if self.notes else ""
        return (
            f"{self.role:6} {verdict}  model={self.model}  tool_call={self.tool_call}  arguments_ok={self.arguments_ok}"
            f"  structured_ok={self.structured_ok}  latency={self.latency_s:.1f}s  {speed}{extra}"
        )


async def check_role(provider: Provider, role: str) -> CheckResult:
    result = CheckResult(role=role)
    request = LLMRequest(
        role=role,  # type: ignore[arg-type]
        system="You are a software engineer. Use the tools to act.",
        messages=[Message(role="user", content="Read the file app/main.py from line 1. Call the tool now.")],
        tools=[PROBE_TOOL],
        max_tokens=512,
        metadata={"agent": "check"},
    )
    started = time.monotonic()
    try:
        response = await provider.complete(request)
    except LLMError as exc:
        result.error = str(exc)
        return result
    result.latency_s = time.monotonic() - started
    result.model = response.model
    result.answered = bool(response.text or response.tool_calls)
    result.notes = list(response.notes)
    call = next((c for c in response.tool_calls if c.name == "read_file"), None)
    result.tool_call = call is not None
    result.arguments_ok = bool(call and not call.parse_error and call.arguments.get("path") == "app/main.py")
    if response.usage.output_tokens and result.latency_s:
        result.output_tokens_per_s = response.usage.output_tokens / result.latency_s
    result.structured_ok = await _check_structured(provider, role, result)
    result.ok = result.answered and result.arguments_ok and result.structured_ok
    return result


async def _check_structured(provider: Provider, role: str, result: CheckResult) -> bool:
    request = LLMRequest(
        role=role,  # type: ignore[arg-type]
        system="You turn issues into acceptance criteria.",
        messages=[
            Message(
                role="user",
                content="Issue: aging_report needs a `buckets` parameter, default (30, 60, 90). Give two acceptance "
                "criteria (ids AC1, AC2) and a one-line summary as your final answer.",
            )
        ],
        tools=[ToolSchema(name="finish", description="Submit the criteria.", parameters=ANSWER_SCHEMA)],
        response_schema=ANSWER_SCHEMA,
        max_tokens=512,
        metadata={"agent": "check"},
    )
    try:
        response = await provider.complete(request)
    except LLMError as exc:
        result.notes.append(f"structured answer failed: {exc}")
        return False
    call = next((c for c in response.tool_calls if c.name == "finish"), None)
    if call is None or call.parse_error:
        result.notes.append("structured answer: no valid JSON object")
        return False
    try:
        answer = _Answer.model_validate(call.arguments)
    except ValidationError as exc:
        result.notes.append(f"structured answer does not match the schema: {exc.errors()[0]['msg']}")
        return False
    return len(answer.criteria) >= 1


async def check_provider(provider: Provider) -> list[CheckResult]:
    return [await check_role(provider, "strong"), await check_role(provider, "fast")]
