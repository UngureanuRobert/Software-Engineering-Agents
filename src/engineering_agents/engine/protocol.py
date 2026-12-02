"""The contract between the deterministic orchestration code and the activities that do I/O.

The orchestration (flow, supervisor, agent loop, node runners) only talks to an ``Executor``. The local engine
implements it with direct calls; the Temporal engine implements it with activities, timers, signals and
``asyncio.gather`` inside a workflow — so the same code runs durably. Payloads stay small: transcripts, tool outputs
and reports live in their stores and are referenced by id.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, Field

from engineering_agents.domain.models import Approval, Usage
from engineering_agents.llm.types import Message, ToolCall

T = TypeVar("T", bound=BaseModel)


class ScopeModel(BaseModel):
    files: list[str] = Field(default_factory=list)
    dirs: list[str] = Field(default_factory=list)
    tests_only: bool = False
    unrestricted: bool = False


class TranscriptStart(BaseModel):
    transcript_id: str
    messages: list[Message]


class TranscriptAppend(BaseModel):
    transcript_id: str
    seq: int
    message: Message


class LLMStepInput(BaseModel):
    task_id: str
    node_id: str
    agent: str
    transcript_id: str
    seq: int = Field(description="index the assistant message will have in the transcript")
    tools: list[str]
    finish_schema: dict[str, Any]
    finish_description: str
    role: str = "strong"
    force_finish: bool = Field(
        default=False, description="only `finish` is offered and the answer is constrained to its schema"
    )
    temperature: float | None = Field(default=None, description="None: the configured temperature")


class LLMStepOutput(BaseModel):
    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    model: str = ""
    stop_reason: str = ""
    reused: bool = False
    notes: list[str] = Field(default_factory=list)


class ToolCallInput(BaseModel):
    task_id: str
    node_id: str
    agent: str
    transcript_id: str
    seq: int
    step: int
    call: ToolCall
    repo: str
    profile: str
    base_sha: str
    tree: str
    lane: str = "main"
    scope: ScopeModel = Field(default_factory=ScopeModel)


class ToolCallOutput(BaseModel):
    ok: bool
    content: str
    tree_out: str = ""
    changed: bool = False
    denied: bool = False
    sandbox_runs: int = 0
    sandbox_seconds: float = 0.0
    reused: bool = False
    transient: bool = Field(default=False, description="infrastructure or limit failure: repeating the call may help")


class Signals(BaseModel):
    """Inputs from people while a task runs: approval decisions, clarification answers, cancellation."""

    approvals: dict[str, tuple[str, str, str]] = Field(default_factory=dict, description="id -> (decision, by, reason)")
    answers: list[str] = Field(default_factory=list)
    clarification_declined: bool = False
    cancel: bool = False


class Executor(Protocol):
    async def llm_step(self, inp: LLMStepInput) -> LLMStepOutput: ...

    async def tool_call(self, inp: ToolCallInput) -> ToolCallOutput: ...

    async def call(self, name: str, inp: BaseModel, out: type[T]) -> T: ...

    def now(self) -> datetime: ...

    async def gather(self, *aws: Awaitable[Any]) -> list[Any]: ...

    async def wait(self, condition: Callable[[], bool], timeout_s: float) -> bool: ...

    @property
    def signals(self) -> Signals: ...


class ApprovalsRequested(BaseModel):
    task_id: str
    approvals: list[Approval]
