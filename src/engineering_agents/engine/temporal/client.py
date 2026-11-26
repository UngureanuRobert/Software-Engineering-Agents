"""Starting, signalling and querying task workflows; the benchmark driver for the Temporal engine."""

from __future__ import annotations

import asyncio
from typing import Any

from temporalio.client import Client, WorkflowHandle

from engineering_agents.config import Settings
from engineering_agents.domain.models import TaskSpecInput, TaskState
from engineering_agents.engine.temporal.worker import connect
from engineering_agents.engine.temporal.workflows import SoftwareTaskWorkflow, WorkflowInput
from engineering_agents.evals.runner import Operator
from engineering_agents.evals.tasks import TaskSpec
from engineering_agents.repo.store import RepoStore


def workflow_id(task_id: str) -> str:
    return f"task-{task_id}"


class TemporalEngine:
    def __init__(self, client: Client, settings: Settings, store: RepoStore) -> None:
        self.client = client
        self.settings = settings
        self.store = store

    @classmethod
    async def create(cls, settings: Settings) -> TemporalEngine:
        return cls(await connect(settings), settings, RepoStore(settings.repos_dir))

    async def start(self, spec: TaskSpecInput) -> WorkflowHandle[Any, Any]:
        base_sha = self.store.resolve(spec.repo, spec.base_ref)
        return await self.client.start_workflow(
            SoftwareTaskWorkflow.run,
            WorkflowInput(
                spec=spec,
                base_sha=base_sha,
                queue_agents=self.settings.queue_agents,
                queue_sandbox=self.settings.queue_sandbox,
            ),
            id=workflow_id(spec.task_id),
            task_queue=self.settings.queue_workflows,
        )

    def handle(self, task_id: str) -> WorkflowHandle[Any, Any]:
        return self.client.get_workflow_handle(workflow_id(task_id))

    async def state(self, task_id: str) -> dict[str, Any] | None:
        state: dict[str, Any] | None = await self.handle(task_id).query(SoftwareTaskWorkflow.state)
        return state

    async def approve(self, task_id: str, approval_id: str, *, by: str, reason: str = "", approve: bool = True) -> None:
        await self.handle(task_id).signal(
            SoftwareTaskWorkflow.approve, args=[approval_id, "approve" if approve else "reject", by, reason]
        )

    async def answer(self, task_id: str, text: str) -> None:
        await self.handle(task_id).signal(SoftwareTaskWorkflow.answer, text)

    async def decline_clarification(self, task_id: str) -> None:
        await self.handle(task_id).signal(SoftwareTaskWorkflow.decline_clarification)

    async def cancel(self, task_id: str) -> None:
        await self.handle(task_id).signal(SoftwareTaskWorkflow.cancel)


class TemporalDriver:
    """Benchmark driver: runs each task as a workflow and plays the operator through signals."""

    def __init__(self, engine: TemporalEngine, poll_s: float = 2.0) -> None:
        self.engine = engine
        self.poll_s = poll_s

    @classmethod
    async def connect(cls, settings: Settings) -> TemporalDriver:
        return cls(await TemporalEngine.create(settings))

    async def run(self, spec: TaskSpecInput, task: TaskSpec) -> TaskState:
        operator = Operator(task)
        handle = await self.engine.start(spec)
        result_task = asyncio.ensure_future(handle.result())
        try:
            return await self._drive(spec, operator, result_task)
        except asyncio.CancelledError:  # the run's time cap: cancel the workflow too, not only the polling
            result_task.cancel()
            await asyncio.shield(self.engine.cancel(spec.task_id))
            raise

    async def _drive(self, spec: TaskSpecInput, operator: Operator, result_task: asyncio.Future[Any]) -> TaskState:
        handled: set[str] = set()
        while not result_task.done():
            await asyncio.sleep(self.poll_s)
            state = await self.engine.state(spec.task_id)
            if not state:
                continue
            for approval in state.get("approvals", []):
                if approval["status"] == "pending" and approval["id"] not in handled:
                    ok, reason = operator.approval(approval["kind"])
                    await self.engine.approve(
                        spec.task_id, approval["id"], by="benchmark-operator", reason=reason, approve=ok
                    )
                    handled.add(approval["id"])
            answered = len(state.get("clarification_answers", []))
            key = f"clarify-{answered}"
            if state.get("status") == "awaiting_clarification" and key not in handled:
                answer = operator.clarification()
                if answer and answered == 0:
                    await self.engine.answer(spec.task_id, answer)
                else:
                    await self.engine.decline_clarification(spec.task_id)
                handled.add(key)
        return TaskState.model_validate(result_task.result())
