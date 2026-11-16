"""The API drives tasks through one interface, whichever engine runs them.

local:    the workflow runs inside the API process (development; a restart loses running tasks, not their history).
temporal: the API starts workflows and sends signals; workers run them durably.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Protocol

from engineering_agents.config import Settings
from engineering_agents.domain.models import TaskSpecInput, TaskState
from engineering_agents.engine.runtime import Runtime
from engineering_agents.observability.metrics import TASKS_ACTIVE

log = logging.getLogger("engineering_agents.api")


class NotRunning(RuntimeError):
    """The task is not running in a place this API can signal."""


class EngineAdapter(Protocol):
    name: str

    async def start(self, spec: TaskSpecInput) -> str: ...
    async def approve(self, task_id: str, approval_id: str, *, by: str, reason: str, approve: bool) -> None: ...
    async def answer(self, task_id: str, text: str) -> None: ...
    async def decline_clarification(self, task_id: str) -> None: ...
    async def cancel(self, task_id: str) -> None: ...
    async def ready(self) -> None: ...
    async def close(self) -> None: ...


class LocalAdapter:
    name = "local"

    def __init__(self, runtime: Runtime) -> None:
        from engineering_agents.engine.local import LocalEngine

        self.engine = LocalEngine(runtime)
        self.jobs: dict[str, asyncio.Task[TaskState]] = {}

    def _live(self, task_id: str) -> None:
        job = self.jobs.get(task_id)
        if job is None or job.done():
            raise NotRunning(f"task {task_id} is not running in this process")

    async def start(self, spec: TaskSpecInput) -> str:
        job = self.engine.start(spec)
        self.jobs[spec.task_id] = job
        TASKS_ACTIVE.inc()

        def finished(task: asyncio.Task[TaskState]) -> None:
            TASKS_ACTIVE.dec()
            if not task.cancelled() and task.exception() is not None:
                log.error("task %s crashed", spec.task_id, exc_info=task.exception())

        job.add_done_callback(finished)
        return f"local-{spec.task_id}"

    async def approve(self, task_id: str, approval_id: str, *, by: str, reason: str, approve: bool) -> None:
        self._live(task_id)
        self.engine.approve(task_id, approval_id, by=by, reason=reason, approve=approve)

    async def answer(self, task_id: str, text: str) -> None:
        self._live(task_id)
        self.engine.answer(task_id, text)

    async def decline_clarification(self, task_id: str) -> None:
        self._live(task_id)
        self.engine.decline_clarification(task_id)

    async def cancel(self, task_id: str) -> None:
        self._live(task_id)
        self.engine.cancel(task_id)

    async def ready(self) -> None:
        return None

    async def close(self) -> None:
        for job in self.jobs.values():
            job.cancel()
        await asyncio.gather(*self.jobs.values(), return_exceptions=True)


class TemporalAdapter:
    name = "temporal"

    def __init__(self, engine: Any) -> None:
        self.engine = engine

    @classmethod
    async def connect(cls, settings: Settings) -> TemporalAdapter:
        from engineering_agents.engine.temporal.client import TemporalEngine

        return cls(await TemporalEngine.create(settings))

    async def _signal(self, coro: Any) -> None:
        from temporalio.service import RPCError

        try:
            await coro
        except RPCError as exc:
            raise NotRunning(str(exc)) from exc

    async def start(self, spec: TaskSpecInput) -> str:
        handle = await self.engine.start(spec)
        return str(handle.id)

    async def approve(self, task_id: str, approval_id: str, *, by: str, reason: str, approve: bool) -> None:
        await self._signal(self.engine.approve(task_id, approval_id, by=by, reason=reason, approve=approve))

    async def answer(self, task_id: str, text: str) -> None:
        await self._signal(self.engine.answer(task_id, text))

    async def decline_clarification(self, task_id: str) -> None:
        await self._signal(self.engine.decline_clarification(task_id))

    async def cancel(self, task_id: str) -> None:
        await self._signal(self.engine.cancel(task_id))

    async def ready(self) -> None:
        await self.engine.client.service_client.check_health()

    async def close(self) -> None:
        return None


async def make_engine(settings: Settings, runtime: Runtime | None = None) -> EngineAdapter:
    if settings.engine == "temporal":
        return await TemporalAdapter.connect(settings)
    if runtime is None:
        from engineering_agents.engine.runtime import build_runtime

        runtime = build_runtime(settings, use_postgres=settings.store == "postgres")
    return LocalAdapter(runtime)
