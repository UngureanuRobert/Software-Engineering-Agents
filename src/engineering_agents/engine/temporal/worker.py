"""Temporal workers: the workflow worker and the activity workers (agents queue, sandbox queue)."""

from __future__ import annotations

import asyncio
import logging
import typing
from collections.abc import Callable
from typing import Any

from temporalio import activity
from temporalio.client import Client
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.worker import Worker

from engineering_agents.config import Settings
from engineering_agents.engine.activities import Activities
from engineering_agents.engine.runtime import Runtime, build_runtime
from engineering_agents.engine.temporal.workflows import SoftwareTaskWorkflow

log = logging.getLogger(__name__)

AGENT_ACTIVITIES = {
    "transcript_start",
    "transcript_append",
    "llm_step",
    "tool_call",
    "repo_context",
    "change_context",
    "merge_lanes",
    "deliver",
    "oracle_apply",
    "set_aside_tests",
    "inject_fault",
    "record_events",
    "cleanup",
}
SANDBOX_ACTIVITIES = {"run_checks", "cross_check", "tool_call"}


HEARTBEAT_EVERY_S = 10.0


def _as_activity(name: str, method: Callable[..., Any]) -> Callable[..., Any]:
    """Temporal cannot decorate bound methods; wrap each one in a plain function with resolved type hints.

    While the activity runs it heartbeats every few seconds, so a worker that dies is noticed after the workflow's
    heartbeat timeout (minutes) instead of the activity's whole start-to-close timeout (up to half an hour)."""

    async def run(inp: Any) -> Any:
        done = asyncio.Event()

        async def beat() -> None:
            while not done.is_set():
                activity.heartbeat()
                try:
                    await asyncio.wait_for(done.wait(), timeout=HEARTBEAT_EVERY_S)
                except TimeoutError:
                    continue

        beating = asyncio.create_task(beat())
        try:
            return await method(inp)
        finally:
            done.set()
            await beating

    hints = typing.get_type_hints(method)
    run.__annotations__ = {"inp": hints["inp"], "return": hints["return"]}
    run.__name__ = run.__qualname__ = name
    return activity.defn(name=name)(run)


def activity_functions(acts: Activities, names: set[str]) -> list[Callable[..., Any]]:
    return [_as_activity(name, fn) for name, fn in acts.registry().items() if name in names]  # type: ignore[arg-type]


async def connect(settings: Settings) -> Client:
    from engineering_agents.observability.setup import temporal_interceptors

    return await Client.connect(
        settings.temporal_address,
        namespace=settings.temporal_namespace,
        data_converter=pydantic_data_converter,
        interceptors=temporal_interceptors(settings),
    )


QUEUES = ("workflows", "agents", "sandbox")


def parse_queues(queues: str) -> set[str]:
    """ "all" or a comma separated subset of workflows, agents, sandbox."""
    wanted = set(QUEUES) if queues.strip() == "all" else {q.strip() for q in queues.split(",") if q.strip()}
    unknown = wanted - set(QUEUES)
    if unknown or not wanted:
        raise ValueError(f"unknown queues {sorted(unknown)}; use all or a comma list of {', '.join(QUEUES)}")
    return wanted


def workers(client: Client, settings: Settings, runtime: Runtime, queues: str = "all") -> list[Worker]:
    wanted = parse_queues(queues)
    acts = Activities(runtime)
    built: list[Worker] = []
    if "workflows" in wanted:
        built.append(Worker(client, task_queue=settings.queue_workflows, workflows=[SoftwareTaskWorkflow]))
    if "agents" in wanted:
        built.append(
            Worker(
                client,
                task_queue=settings.queue_agents,
                activities=activity_functions(acts, AGENT_ACTIVITIES),
                max_concurrent_activities=16,
            )
        )
    if "sandbox" in wanted:
        built.append(
            Worker(
                client,
                task_queue=settings.queue_sandbox,
                activities=activity_functions(acts, SANDBOX_ACTIVITIES),
                max_concurrent_activities=max(1, settings.sandbox_concurrency),
            )
        )
    return built


async def run_worker(settings: Settings, queues: str = "all") -> None:
    from engineering_agents.observability.setup import configure_logging, configure_tracing, start_metrics_server

    configure_logging(settings)
    configure_tracing(settings, f"engineering-agents-worker-{settings.worker_name}")
    start_metrics_server(settings)
    client = await connect(settings)
    # only the sandbox queue executes code; the other workers never get a Docker/Kubernetes client
    runtime = build_runtime(
        settings, use_postgres=settings.store == "postgres", with_sandbox="sandbox" in parse_queues(queues)
    )
    log.info("starting Temporal workers for %s on %s", queues, settings.temporal_address)
    await asyncio.gather(*(w.run() for w in workers(client, settings, runtime, queues)))
