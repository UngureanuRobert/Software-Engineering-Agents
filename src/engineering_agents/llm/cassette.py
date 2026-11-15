"""Record and replay LLM calls (cassettes).

``record`` wraps a real provider and appends every request/response pair to ``<dir>/<key>.jsonl``; ``replay`` serves
the recorded responses in order for the same key (task id + agent + node), and reports where a prompt diverged from
the recording. This reproduces a run exactly — e.g. a Qwen run from the RunPod GPU — to debug the orchestrator
without the GPU.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from pathlib import Path

from engineering_agents.llm.types import LLMError, LLMRequest, LLMResponse, Provider


def request_hash(request: LLMRequest) -> str:
    payload = json.dumps(
        {
            "system": request.system,
            "messages": [m.model_dump() for m in request.messages],
            "tools": [t.name for t in request.tools],
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def cassette_key(request: LLMRequest) -> str:
    meta = request.metadata
    return f"{meta.get('task', 'task')}__{meta.get('node', 'node')}__{meta.get('agent', 'agent')}"


class RecordingProvider(Provider):
    def __init__(self, inner: Provider, directory: Path) -> None:
        self.inner = inner
        self.name = inner.name
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)

    def model_for(self, request: LLMRequest) -> str:
        return self.inner.model_for(request)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        response = await self.inner.complete(request)
        line = {
            "hash": request_hash(request),
            "step": len(request.messages),
            "response": response.model_dump(mode="json"),
        }
        with (self.directory / f"{cassette_key(request)}.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
        return response


class ReplayProvider(Provider):
    name = "replay"

    def __init__(self, directory: Path, *, strict: bool = False) -> None:
        self.directory = directory
        self.strict = strict
        self.position: dict[str, int] = defaultdict(int)
        self.divergences: list[str] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        key = cassette_key(request)
        path = self.directory / f"{key}.jsonl"
        if not path.exists():
            raise LLMError(f"replay: no cassette for {key}")
        lines = path.read_text(encoding="utf-8").splitlines()
        index = self.position[key]
        if index >= len(lines):
            raise LLMError(f"replay: cassette {key} has only {len(lines)} responses")
        self.position[key] += 1
        entry = json.loads(lines[index])
        if entry["hash"] != request_hash(request):
            note = f"{key} step {index}: prompt differs from the recording"
            self.divergences.append(note)
            if self.strict:
                raise LLMError(f"replay: {note}")
        return LLMResponse.model_validate(entry["response"])
