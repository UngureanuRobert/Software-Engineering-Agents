"""At most N model calls in flight from this process.

A local model server has a fixed number of parallel slots (``OLLAMA_NUM_PARALLEL``). More requests than slots do not
run faster: they queue on the server, evict each other's prompt cache and every call re-reads its whole prompt. On
the first GPU runs, 12 agents on 6 slots made the median call 5 to 10 times slower than one task alone (3 s against
17 to 37 s). The wait happens here, before the request is sent, so the latency and cost a call reports stay its own.
"""

from __future__ import annotations

import asyncio

from engineering_agents.llm.types import LLMRequest, LLMResponse, Provider


class LimitedProvider(Provider):
    def __init__(self, inner: Provider, limit: int) -> None:
        self.inner = inner
        self.limit = max(1, limit)
        self.name = inner.name
        self._semaphores: dict[int, asyncio.Semaphore] = {}

    def model_for(self, request: LLMRequest) -> str:
        return self.inner.model_for(request)

    def _semaphore(self) -> asyncio.Semaphore:
        loop = id(asyncio.get_running_loop())  # one per event loop (tests and CLI commands each run their own)
        if loop not in self._semaphores:
            self._semaphores[loop] = asyncio.Semaphore(self.limit)
        return self._semaphores[loop]

    async def complete(self, request: LLMRequest) -> LLMResponse:
        async with self._semaphore():
            return await self.inner.complete(request)
