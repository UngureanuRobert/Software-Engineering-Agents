"""Provider-neutral LLM types: messages with tool calls, tool schemas, responses with usage."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Literal

from pydantic import BaseModel, Field


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    parse_error: str = Field(default="", description="set when the model's arguments were not valid JSON")


class Message(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str = ""
    name: str = ""
    is_error: bool = False
    raw: list[dict[str, Any]] | None = Field(
        default=None, description="provider-native content blocks (e.g. reasoning blocks), replayed unchanged"
    )
    provider: str = ""
    meta: dict[str, Any] | None = Field(
        default=None, description="Software Engineering Agents bookkeeping (usage, tool output); not sent"
    )


class ToolSchema(BaseModel):
    name: str
    description: str
    parameters: dict[str, Any]


class LLMUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


class LLMRequest(BaseModel):
    role: Literal["strong", "fast"] = "strong"
    model: str = ""
    system: str
    messages: list[Message]
    tools: list[ToolSchema] = Field(default_factory=list)
    max_tokens: int = 8_192
    metadata: dict[str, str] = Field(default_factory=dict)
    temperature: float | None = Field(default=None, description="None: the provider's configured temperature")
    seed: int | None = Field(default=None, description="sampling seed, so a sampled step can be reproduced")
    response_schema: dict[str, Any] | None = Field(
        default=None,
        description="the answer must be the `finish` arguments, one JSON object of this schema; `tools` then holds "
        "only `finish`. Providers with constrained decoding (Ollama, vLLM) enforce the schema while the model writes.",
    )


class LLMResponse(BaseModel):
    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    usage: LLMUsage = Field(default_factory=LLMUsage)
    stop_reason: str = ""
    model: str = ""
    provider: str = ""
    latency_s: float = 0.0
    cost_usd: float = 0.0
    raw: list[dict[str, Any]] | None = None
    notes: list[str] = Field(default_factory=list, description="normalisations applied to the model output")

    def as_message(self) -> Message:
        return Message(
            role="assistant", content=self.text, tool_calls=self.tool_calls, raw=self.raw, provider=self.provider
        )


class LLMError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = False, status: int | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status = status  # the HTTP status when the server answered; None when it could not be reached


class Provider(ABC):
    name = "abstract"

    @abstractmethod
    async def complete(self, request: LLMRequest) -> LLMResponse: ...

    def model_for(self, request: LLMRequest) -> str:
        return request.model
