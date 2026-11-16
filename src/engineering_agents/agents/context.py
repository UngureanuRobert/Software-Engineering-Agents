"""Keep an agent's request inside the model's context window.

A model server that receives more tokens than its window either fails or (Ollama) silently drops the *start* of the
prompt — the task and the instructions. Before every model call the request is measured and, if it would not fit,
the content of the oldest tool results is shortened (oldest first), then older assistant text. The task message and
the most recent exchanges are never touched; message order and tool call / result pairing stay intact, so every
provider accepts the result. The transcript itself keeps everything: only the request is compacted, and the same
transcript always compacts the same way (replays and retries see identical requests).
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from engineering_agents.llm.types import Message, ToolSchema

CHARS_PER_TOKEN = 3.5  # conservative for code and JSON
KEEP_RECENT = 6
KEEP_CHARS = 300


def estimate_tokens(messages: Sequence[Message], system: str = "", tools: Sequence[ToolSchema] = ()) -> int:
    chars = len(system)
    for m in messages:
        chars += len(m.content) + 16
        chars += sum(len(c.name) + len(json.dumps(c.arguments, default=str)) for c in m.tool_calls)
        if m.raw:
            chars += len(json.dumps(m.raw, default=str))
    chars += sum(len(t.name) + len(t.description) + len(json.dumps(t.parameters)) for t in tools)
    return int(chars / CHARS_PER_TOKEN)


def _shorten(message: Message) -> tuple[Message, int]:
    removed = len(message.content) - KEEP_CHARS
    note = f"\n[... {removed} characters elided to fit the context window; repeat the tool call if you need them]"
    return message.model_copy(update={"content": message.content[:KEEP_CHARS] + note}), removed - len(note)


def fit_context(
    messages: Sequence[Message], budget_tokens: int, *, system: str = "", tools: Sequence[ToolSchema] = ()
) -> tuple[list[Message], int]:
    """Return the messages to send and how many were shortened."""
    out = list(messages)
    total = estimate_tokens(out, system, tools)
    if total <= budget_tokens:
        return out, 0
    shortened = 0
    last_editable = max(1, len(out) - KEEP_RECENT)
    for roles in (("tool",), ("assistant", "user")):
        for i in range(1, last_editable):
            message = out[i]
            if message.role not in roles or len(message.content) <= KEEP_CHARS * 2:
                continue
            out[i], saved = _shorten(message)
            shortened += 1
            total -= int(saved / CHARS_PER_TOKEN)
            if total <= budget_tokens:
                return out, shortened
    return out, shortened
