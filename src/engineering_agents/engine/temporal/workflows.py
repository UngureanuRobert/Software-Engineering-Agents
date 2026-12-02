"""The Temporal workflow: the same deterministic task flow, with every I/O step as an activity.

- one workflow per software task (id ``task-<task_id>``);
- every model step and every tool call is its own activity, so a crashed worker resumes at the next step and a
  completed model call is never paid for twice;
- tool calls that execute code go to the sandbox task queue, everything else to the agents queue;
- approvals, clarification answers and cancellation are signals; the current state is a query.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any, TypeVar

from pydantic import BaseModel
from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from engineering_agents.domain.models import TaskSpecInput, TaskState
    from engineering_agents.engine.flow import run_task
    from engineering_agents.engine.protocol import LLMStepInput, LLMStepOutput, Signals, ToolCallInput, ToolCallOutput
    from engineering_agents.tools.policy import SANDBOX_TOOLS

T = TypeVar("T", bound=BaseModel)

QUEUE_AGENTS = "engineering-agents-agents"
QUEUE_SANDBOX = "engineering-agents-sandbox"
SANDBOX_ACTIVITIES = {"run_checks", "cross_check"}

RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(minutes=1),
    maximum_attempts=4,
)
# activities heartbeat every 10 s (worker.HEARTBEAT_EVERY_S): a dead worker's activity is retried elsewhere after this
HEARTBEAT_TIMEOUT = timedelta(minutes=2)
TIMEOUTS = {
    "llm_step": timedelta(minutes=12),
    "tool_call": timedelta(minutes=12),
    "run_checks": timedelta(minutes=30),
    "repo_context": timedelta(minutes=5),
    "change_context": timedelta(minutes=5),
}


class WorkflowInput(BaseModel):
    spec: TaskSpecInput
    base_sha: str
    queue_agents: str = QUEUE_AGENTS
    queue_sandbox: str = QUEUE_SANDBOX


class TemporalExecutor:
    def __init__(self, wf: SoftwareTaskWorkflow, queue_agents: str, queue_sandbox: str) -> None:
        self.wf = wf
        self.queue_agents = queue_agents
        self.queue_sandbox = queue_sandbox

    async def _activity(self, name: str, inp: BaseModel, out: type[T], queue: str) -> T:
        result = await workflow.execute_activity(
            name,
            inp,
            result_type=out,
            task_queue=queue,
            start_to_close_timeout=TIMEOUTS.get(name, timedelta(minutes=5)),
            heartbeat_timeout=HEARTBEAT_TIMEOUT,
            retry_policy=RETRY,
        )
        return result

    async def llm_step(self, inp: LLMStepInput) -> LLMStepOutput:
        return await self._activity("llm_step", inp, LLMStepOutput, self.queue_agents)

    async def tool_call(self, inp: ToolCallInput) -> ToolCallOutput:
        queue = self.queue_sandbox if inp.call.name in SANDBOX_TOOLS else self.queue_agents
        return await self._activity("tool_call", inp, ToolCallOutput, queue)

    async def call(self, name: str, inp: BaseModel, out: type[T]) -> T:
        queue = self.queue_sandbox if name in SANDBOX_ACTIVITIES else self.queue_agents
        result = await self._activity(name, inp, out, queue)
        if name == "record_events":
            self.wf.snapshot = getattr(inp, "state", None) or self.wf.snapshot
        return result

    def now(self) -> datetime:
        return workflow.now()

    async def gather(self, *aws: Awaitable[Any]) -> list[Any]:
        return list(await asyncio.gather(*aws))

    async def wait(self, condition: Callable[[], bool], timeout_s: float) -> bool:
        try:
            await workflow.wait_condition(condition, timeout=timedelta(seconds=timeout_s))
        except TimeoutError:
            return False
        return True

    @property
    def signals(self) -> Signals:
        return self.wf.signals


@workflow.defn(name="SoftwareTask")
class SoftwareTaskWorkflow:
    def __init__(self) -> None:
        self.signals = Signals()
        self.snapshot: dict[str, Any] | None = None

    @workflow.run
    async def run(self, inp: WorkflowInput) -> dict[str, Any]:
        executor = TemporalExecutor(self, inp.queue_agents, inp.queue_sandbox)
        state: TaskState = await run_task(executor, inp.spec, base_sha=inp.base_sha)
        self.snapshot = state.model_dump(mode="json")
        return self.snapshot

    @workflow.signal
    def approve(self, approval_id: str, decision: str, by: str, reason: str) -> None:
        self.signals.approvals[approval_id] = (decision, by, reason)

    @workflow.signal
    def answer(self, text: str) -> None:
        self.signals.answers.append(text)

    @workflow.signal
    def decline_clarification(self) -> None:
        self.signals.clarification_declined = True

    @workflow.signal
    def cancel(self) -> None:
        self.signals.cancel = True

    @workflow.query
    def state(self) -> dict[str, Any] | None:
        return self.snapshot
