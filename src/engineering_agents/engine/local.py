"""The local engine: runs the task workflow in-process (tests, development, benchmark runs without Temporal).

Same orchestration code, same activities; only durability differs (a crash loses the in-memory workflow, though the
transcripts and checkpoints it wrote survive and are reused if the task is restarted with the same id).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, TypeVar

from pydantic import BaseModel

from engineering_agents.domain.models import TaskSpecInput, TaskState
from engineering_agents.engine.activities import Activities
from engineering_agents.engine.flow import run_task
from engineering_agents.engine.protocol import LLMStepInput, LLMStepOutput, Signals, ToolCallInput, ToolCallOutput
from engineering_agents.engine.runtime import Runtime

T = TypeVar("T", bound=BaseModel)


class LocalExecutor:
    def __init__(self, activities: Activities, signals: Signals | None = None, *, poll_s: float = 0.2) -> None:
        self.activities = activities
        self._signals = signals or Signals()
        self._registry = activities.registry()
        self.poll_s = poll_s

    async def llm_step(self, inp: LLMStepInput) -> LLMStepOutput:
        return await self.activities.llm_step(inp)

    async def tool_call(self, inp: ToolCallInput) -> ToolCallOutput:
        return await self.activities.tool_call(inp)

    async def call(self, name: str, inp: BaseModel, out: type[T]) -> T:
        fn = self._registry[name]
        result = await fn(inp)  # type: ignore[operator]
        return out.model_validate(result.model_dump()) if not isinstance(result, out) else result

    def now(self) -> datetime:
        return datetime.now(UTC)

    async def gather(self, *aws: Awaitable[Any]) -> list[Any]:
        return list(await asyncio.gather(*aws))

    async def wait(self, condition: Callable[[], bool], timeout_s: float) -> bool:
        deadline = asyncio.get_running_loop().time() + timeout_s
        while not condition():
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(self.poll_s)
        return True

    @property
    def signals(self) -> Signals:
        return self._signals


class LocalEngine:
    """Start tasks in the current event loop; signals are delivered through ``signals(task_id)``."""

    def __init__(self, runtime: Runtime) -> None:
        self.runtime = runtime
        self.activities = Activities(runtime)
        self._signals: dict[str, Signals] = {}
        self._tasks: dict[str, asyncio.Task[TaskState]] = {}

    def signals(self, task_id: str) -> Signals:
        return self._signals.setdefault(task_id, Signals())

    async def run(self, spec: TaskSpecInput) -> TaskState:
        base_sha = self.runtime.store.resolve(spec.repo, spec.base_ref)
        executor = LocalExecutor(self.activities, self.signals(spec.task_id))
        return await run_task(executor, spec, base_sha=base_sha)

    def start(self, spec: TaskSpecInput) -> asyncio.Task[TaskState]:
        task = asyncio.create_task(self.run(spec), name=f"engineering-agents-{spec.task_id}")
        self._tasks[spec.task_id] = task
        return task

    def approve(self, task_id: str, approval_id: str, *, by: str, reason: str = "", approve: bool = True) -> None:
        self.signals(task_id).approvals[approval_id] = ("approve" if approve else "reject", by, reason)

    def answer(self, task_id: str, text: str) -> None:
        self.signals(task_id).answers.append(text)

    def decline_clarification(self, task_id: str) -> None:
        self.signals(task_id).clarification_declined = True

    def cancel(self, task_id: str) -> None:
        self.signals(task_id).cancel = True
