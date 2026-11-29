"""The benchmark's cost guards: the estimate printed before a run and the run's time cap."""

from __future__ import annotations

import asyncio
from pathlib import Path

from engineering_agents.domain.models import Mode, TaskSpecInput, TaskState
from engineering_agents.evals.runner import BenchConfig, LocalDriver, estimate, run_benchmark
from engineering_agents.evals.tasks import TaskSpec
from engineering_agents.repo.store import RepoStore


def test_estimate_from_the_measured_runs() -> None:
    # 24 graph tasks, 3 at a time: the development run took about 10 hours on the A40
    line = estimate(Mode.GRAPH, 24, 3, 0.6)
    assert "about 10.5 h" in line and "about $6.30 at $0.6/h" in line
    assert estimate(Mode.SINGLE, 8, 6).startswith("estimate: 8 single task(s) x ~13 min")
    assert estimate(Mode.ORACLE, 24, 6) == "" and estimate(Mode.GRAPH, 0, 3) == ""


class _Engine:
    """Starts a task that never ends by itself (the local engine's interface, as far as the driver uses it)."""

    def __init__(self) -> None:
        self.runtime = type("R", (), {"events": type("E", (), {"latest": {}})()})()
        self.job: asyncio.Task[TaskState] | None = None

    def start(self, spec: TaskSpecInput) -> asyncio.Task[TaskState]:
        async def forever() -> TaskState:
            await asyncio.sleep(3600)
            raise AssertionError("not reached")

        self.job = asyncio.create_task(forever())
        return self.job


async def test_cancelling_the_local_driver_stops_the_task_itself() -> None:
    engine = _Engine()
    spec = TaskSpecInput(task_id="t", repo="r", issue="i")
    driving = asyncio.create_task(LocalDriver(engine, poll_s=0.01).run(spec, None))  # type: ignore[arg-type]
    await asyncio.sleep(0.05)
    driving.cancel()
    await asyncio.gather(driving, return_exceptions=True)
    await asyncio.sleep(0)
    assert engine.job is not None and engine.job.cancelled()


class TimeoutInsideTask:
    """A task whose own code times out (a model call, a sandbox command): that is the task's error, not the cap."""

    async def run(self, spec: TaskSpecInput, task: TaskSpec) -> TaskState:
        raise TimeoutError("the sandbox did not answer")


async def test_a_timeout_inside_a_task_is_not_taken_for_the_cap(tmp_path: Path) -> None:
    config = BenchConfig(suite="dev", ids=["shopapi-order-notes"], mode=Mode.GRAPH)
    for max_hours in (None, 1.0):
        run = await run_benchmark(
            config,
            driver=TimeoutInsideTask(),  # type: ignore[arg-type]
            store=RepoStore(tmp_path / f"repos-{max_hours}"),
            sandbox=None,  # type: ignore[arg-type]
            output=tmp_path / f"run-{max_hours}.json",
            progress=lambda _: None,
            max_hours=max_hours,
        )
        assert run.interrupted == "" and run.finished_at is not None
        assert len(run.results) == 1 and "TimeoutError" in run.results[0].error


class SlowDriver:
    """A task that never ends by itself; records whether it was cancelled."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.cancelled: list[str] = []

    async def run(self, spec: TaskSpecInput, task: TaskSpec) -> TaskState:
        self.started.append(task.id)
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            self.cancelled.append(task.id)
            raise
        raise AssertionError("not reached")


async def test_the_time_cap_stops_the_run_and_leaves_the_tasks_for_resume(tmp_path: Path) -> None:
    driver = SlowDriver()
    lines: list[str] = []
    config = BenchConfig(
        suite="dev",
        ids=["shopapi-coupon-max-redemptions", "shopapi-order-notes", "ledger-money-allocate"],
        mode=Mode.GRAPH,
        concurrency=2,
    )
    run = await run_benchmark(
        config,
        driver=driver,  # type: ignore[arg-type]
        store=RepoStore(tmp_path / "repos"),
        sandbox=None,  # type: ignore[arg-type]
        output=tmp_path / "run.json",
        progress=lines.append,
        max_hours=1 / 3600,  # one second
        price_per_hour=0.6,
    )
    assert run.interrupted == "time cap of 0.000277778 h reached" and run.finished_at is None
    assert run.results == []  # no task gets a result: --resume repeats all of them
    assert len(driver.started) == 2 and sorted(driver.cancelled) == sorted(driver.started)  # the third never started
    assert lines[0].startswith("estimate: 3 graph task(s)") and lines[0].endswith("stops at 0.000277778 h")
    assert sum(line.startswith("STOP") for line in lines) == 2
