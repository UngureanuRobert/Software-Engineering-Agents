"""A sandbox backend wrapper that measures every execution (Prometheus and a span)."""

from __future__ import annotations

from typing import Any

from engineering_agents.observability.metrics import SANDBOX_RUNS, SANDBOX_SECONDS
from engineering_agents.observability.setup import tracer
from engineering_agents.sandbox.base import SandboxBackend, SandboxRequest, SandboxResult


class InstrumentedSandbox(SandboxBackend):
    def __init__(self, inner: SandboxBackend) -> None:
        self.inner = inner
        self.name = inner.name

    def __getattr__(self, item: str) -> Any:  # client, image_for, ... of the wrapped backend
        return getattr(self.inner, item)

    async def run(self, request: SandboxRequest) -> SandboxResult:
        attributes = {
            "engineering_agents.sandbox.profile": request.profile,
            "engineering_agents.sandbox.label": request.label[:60],
        }
        with tracer.start_as_current_span(
            "sandbox " + (request.label or request.argv[0]), attributes=attributes
        ) as span:
            try:
                result = await self.inner.run(request)
            except Exception:
                SANDBOX_RUNS.labels(request.profile, "unavailable").inc()
                raise
            outcome = (
                "timeout" if result.timed_out else "oom" if result.oom_killed else "ok" if result.ok else "nonzero"
            )
            SANDBOX_RUNS.labels(request.profile, outcome).inc()
            SANDBOX_SECONDS.labels(request.profile).observe(result.duration_s)
            span.set_attribute("engineering_agents.sandbox.exit_code", result.exit_code)
            span.set_attribute("engineering_agents.sandbox.outcome", outcome)
            return result

    async def close(self) -> None:
        await self.inner.close()
