"""The task workflow on a real Temporal server (the SDK downloads a dev server on first use)."""

from __future__ import annotations

import asyncio
import typing
import uuid
from pathlib import Path

import pytest
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

from engineering_agents.config import Settings
from engineering_agents.domain.models import Mode, Outcome, TaskSpecInput, TaskState
from engineering_agents.engine.runtime import build_runtime
from engineering_agents.engine.temporal.client import TemporalEngine
from engineering_agents.engine.temporal.worker import workers
from engineering_agents.evals.targets import build_task_repository
from engineering_agents.evals.tasks import load_tasks
from engineering_agents.llm.fake import ScriptedProvider
from engineering_agents.sandbox.local import LocalBackend

pytestmark = [pytest.mark.temporal, pytest.mark.slow]


async def test_oracle_task_with_approval_signal(tmp_path: Path) -> None:
    task = load_tasks(ids=["shopapi-order-notes"], split="all")[0]
    settings = Settings(data_dir=tmp_path, sandbox_backend="local", queue_workflows="wf-" + uuid.uuid4().hex[:6])
    runtime = build_runtime(settings, provider=ScriptedProvider(), sandbox=LocalBackend(allow=True))
    build_task_repository(task, settings.repos_dir, tmp_path / "scratch")
    async with await WorkflowEnvironment.start_local(data_converter=pydantic_data_converter) as env:
        engine = TemporalEngine(env.client, settings, runtime.store)
        running = [asyncio.create_task(w.run()) for w in workers(env.client, settings, runtime)]
        try:
            spec = TaskSpecInput(
                task_id="notes-1",
                repo=task.id,
                issue=task.issue,
                mode=Mode.ORACLE,
                profile=task.repo,
                oracle_patch=task.gold_patch.read_text(encoding="utf-8"),
            )
            handle = await engine.start(spec)
            approval_id = None
            for _ in range(600):
                state = await engine.state(spec.task_id)
                pending = [a for a in (state or {}).get("approvals", []) if a["status"] == "pending"]
                if pending:
                    approval_id = pending[0]["id"]
                    break
                await asyncio.sleep(0.5)
            assert approval_id is not None, "the workflow never asked for approval"
            await engine.approve(spec.task_id, approval_id, by="maria", reason="looks good")
            final = TaskState.model_validate(await handle.result())
        finally:
            for task_ in running:
                task_.cancel()
    assert final.outcome == Outcome.DELIVERED
    assert final.approvals[0].status == "approved" and final.approvals[0].decided_by == "maria"
    assert final.delivery is not None and "migrations/versions/0003_order_notes.py" in final.delivery.files_changed


class CrashingActivities:
    """Wraps the real activities; the first model step 'crashes the worker' right after the model answered."""

    def __init__(self, inner) -> None:  # type: ignore[no-untyped-def]
        self.inner = inner
        self.crashed = False

    def registry(self):  # type: ignore[no-untyped-def]
        functions = dict(self.inner.registry())
        real_step = functions["llm_step"]

        async def llm_step(inp):  # type: ignore[no-untyped-def]
            output = await real_step(inp)
            if not self.crashed:
                self.crashed = True
                raise RuntimeError("worker crashed after the model call (simulated)")
            return output

        llm_step.__annotations__ = typing.get_type_hints(real_step)
        functions["llm_step"] = llm_step
        return functions


async def test_crash_after_a_model_call_does_not_repeat_it(tmp_path: Path, monkeypatch) -> None:
    from engineering_agents.engine.temporal import worker as worker_module
    from engineering_agents.llm.fake import finish, respond

    task = load_tasks(ids=["shopapi-coupon-max-redemptions"], split="all")[0]
    settings = Settings(data_dir=tmp_path, sandbox_backend="local", queue_workflows="wf-" + uuid.uuid4().hex[:6])
    provider = ScriptedProvider(
        {
            "engineer": [
                respond("", [("read_file", {"path": "app/services/coupons.py", "start_line": 1, "end_line": 20})]),
                finish(summary="looked around", files_changed=[]),
            ]
        }
    )
    runtime = build_runtime(settings, provider=provider, sandbox=LocalBackend(allow=True))
    build_task_repository(task, settings.repos_dir, tmp_path / "scratch")
    crashing: list[CrashingActivities] = []
    original = worker_module.Activities

    def patched(rt):  # type: ignore[no-untyped-def]
        wrapper = CrashingActivities(original(rt))
        crashing.append(wrapper)
        return wrapper

    monkeypatch.setattr(worker_module, "Activities", patched)
    async with await WorkflowEnvironment.start_local(data_converter=pydantic_data_converter) as env:
        engine = TemporalEngine(env.client, settings, runtime.store)
        running = [asyncio.create_task(w.run()) for w in workers(env.client, settings, runtime)]
        try:
            spec = TaskSpecInput(task_id="crash-1", repo=task.id, issue=task.issue, mode=Mode.SINGLE, profile=task.repo)
            final = TaskState.model_validate(await (await engine.start(spec)).result())
        finally:
            for task_ in running:
                task_.cancel()
    assert crashing and crashing[0].crashed
    assert len(provider.calls) == 2, "the model call that finished before the crash must not run again"
    engineer = final.last(next(n.kind for n in final.nodes if n.agent == "engineer"))
    assert engineer is not None and engineer.llm_calls == 2
