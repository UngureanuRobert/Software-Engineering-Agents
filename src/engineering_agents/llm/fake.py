"""Scripted providers for tests and for deterministic end-to-end scenarios (no model, no network).

A ``ScriptedProvider`` answers each request with the next entry of the script registered for the requesting agent
(``request.metadata["agent"]``). An entry is a ``LLMResponse``, a ``(text, [(tool, args), ...])`` tuple, or a
callable that receives the request (and can look at the transcript to decide).
"""

from __future__ import annotations

import itertools
from collections import defaultdict, deque
from collections.abc import Callable
from typing import Any

from engineering_agents.llm.types import LLMError, LLMRequest, LLMResponse, LLMUsage, Provider, ToolCall

Entry = LLMResponse | tuple[str, list[tuple[str, dict[str, Any]]]] | Callable[[LLMRequest], LLMResponse]

_ids = itertools.count(1)


def respond(text: str = "", calls: list[tuple[str, dict[str, Any]]] | None = None) -> LLMResponse:
    return LLMResponse(
        text=text,
        tool_calls=[ToolCall(id=f"call_{next(_ids)}", name=n, arguments=a) for n, a in (calls or [])],
        usage=LLMUsage(input_tokens=100, output_tokens=20),
        stop_reason="tool_use" if calls else "end_turn",
        model="fake",
        provider="fake",
    )


def finish(**output: Any) -> LLMResponse:
    return respond("", [("finish", output)])


class ScriptedProvider(Provider):
    name = "fake"

    def __init__(self, scripts: dict[str, list[Entry]] | None = None, *, default: Entry | None = None) -> None:
        self.scripts: dict[str, deque[Entry]] = defaultdict(deque)
        for agent, entries in (scripts or {}).items():
            self.scripts[agent].extend(entries)
        self.default = default
        self.calls: list[LLMRequest] = []

    def add(self, agent: str, *entries: Entry) -> None:
        self.scripts[agent].extend(entries)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls.append(request)
        agent = request.metadata.get("agent", "")
        queue = self.scripts.get(agent)
        entry: Entry | None = queue.popleft() if queue else self.default
        if entry is None:
            raise LLMError(f"fake provider: no scripted response left for agent {agent!r}", retryable=False)
        if callable(entry) and not isinstance(entry, LLMResponse):
            return entry(request)
        if isinstance(entry, tuple):
            return respond(entry[0], entry[1])
        return entry.model_copy(deep=True)
