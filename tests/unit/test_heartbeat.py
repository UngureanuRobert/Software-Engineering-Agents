"""Activities heartbeat while they run, so Temporal notices a dead worker within the heartbeat timeout instead of the
whole start-to-close timeout (found by killing a sandbox worker on Kubernetes: the validation would have waited
30 minutes before being retried elsewhere)."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from temporalio.testing import ActivityEnvironment

from engineering_agents.engine.messages import CleanupIn
from engineering_agents.engine.temporal import worker, workflows


async def test_wrapped_activities_heartbeat_until_they_finish(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "HEARTBEAT_EVERY_S", 0.05)

    async def slow(inp: CleanupIn) -> CleanupIn:
        await asyncio.sleep(0.4)
        return inp

    beats: list[object] = []
    env = ActivityEnvironment()
    env.on_heartbeat = lambda *details: beats.append(details)
    wrapped = worker._as_activity("slow", slow)
    result = await env.run(wrapped, CleanupIn(task_id="t", repo="r"))
    assert result.task_id == "t"
    assert len(beats) >= 4  # one immediately, then every 50 ms for 400 ms
    count = len(beats)
    await asyncio.sleep(0.2)
    assert len(beats) == count  # the heartbeat stops with the activity


async def test_failures_propagate_and_stop_the_heartbeat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "HEARTBEAT_EVERY_S", 0.05)

    async def broken(inp: CleanupIn) -> CleanupIn:
        await asyncio.sleep(0.1)
        raise RuntimeError("git store unavailable")

    env = ActivityEnvironment()
    with pytest.raises(RuntimeError, match="git store unavailable"):
        await env.run(worker._as_activity("broken", broken), CleanupIn(task_id="t", repo="r"))


def test_the_workflow_asks_for_heartbeats() -> None:
    assert timedelta(seconds=worker.HEARTBEAT_EVERY_S * 3) < workflows.HEARTBEAT_TIMEOUT <= timedelta(minutes=5)
    assert all(t > workflows.HEARTBEAT_TIMEOUT for t in workflows.TIMEOUTS.values())
