"""The task workflow: decide, run the ready nodes in parallel, apply their results, wait for people when asked to.

Deterministic: all I/O goes through the executor. The same function is the body of the Temporal workflow and of the
local engine.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from engineering_agents.domain.models import NodeStatus, TaskSpecInput, TaskState
from engineering_agents.engine.messages import CleanupIn, EventsIn
from engineering_agents.engine.nodes import run_node
from engineering_agents.engine.protocol import Executor
from engineering_agents.orchestrator import supervisor as sv

PREPARE = "prepare"


class Recorder:
    """Numbers events deterministically and ships them (with a state snapshot) to the projection store."""

    def __init__(self, ex: Executor, state: TaskState) -> None:
        self.ex = ex
        self.state = state
        self.buffer: list[dict[str, Any]] = []

    def add(self, type_: str, payload: dict[str, Any] | None = None, actor: str = "supervisor") -> None:
        self.state.event_seq += 1
        self.buffer.append(
            {
                "seq": self.state.event_seq,
                "ts": self.ex.now().isoformat(),
                "type": type_,
                "actor": actor,
                "payload": payload or {},
            }
        )

    async def flush(self) -> None:
        from engineering_agents.agents.loop import Ack

        if not self.buffer:
            return
        events, self.buffer = self.buffer, []
        await self.ex.call(
            "record_events",
            EventsIn(task_id=self.state.spec.task_id, events=events, state=self.state.model_dump(mode="json")),
            Ack,
        )


async def run_task(ex: Executor, spec: TaskSpecInput, *, base_sha: str) -> TaskState:
    state = TaskState(spec=spec, base_sha=base_sha, head=base_sha)
    rec = Recorder(ex, state)
    sv.start(state, ex.now())
    rec.add("task_started", {"repo": spec.repo, "base_sha": base_sha, "mode": spec.mode.value})
    await rec.flush()
    while True:
        for event in sv.apply_signals(state, ex.signals, ex.now()):
            rec.add(event.type, dict(event.payload), actor="operator")
        command = sv.decide(state, ex.now())
        if isinstance(command, sv.Finish):
            state.finished_at = ex.now()
            state.status = "finished"
            rec.add("task_finished", {"outcome": command.outcome.value, "reason": command.reason})
            await rec.flush()
            from engineering_agents.agents.loop import Ack

            await ex.call("cleanup", CleanupIn(task_id=spec.task_id, repo=spec.repo), Ack)
            return state
        if isinstance(command, sv.RunNodes):
            sv.mark_running(state, command.nodes, ex.now())
            for node in command.nodes:
                rec.add(
                    "node_started",
                    {
                        "node": node.id,
                        "kind": node.kind.value,
                        "agent": node.agent,
                        "lane": node.lane,
                        "tree_in": node.tree_in,
                    },
                )
            await rec.flush()
            results = await ex.gather(*(run_node(ex, state, node) for node in command.nodes))
            for result in results:
                for event in sv.apply(state, result, ex.now()):
                    rec.add(event.type, dict(event.payload))
                node = state.node(result.node_id)
                rec.add(
                    "node_finished",
                    {
                        "node": node.id,
                        "kind": node.kind.value,
                        "status": node.status.value,
                        "summary": node.summary[:400],
                        "error": node.error[:400],
                        "tree_out": node.tree_out,
                        "llm_calls": result.usage.llm_calls,
                        "tool_calls": result.usage.tool_calls,
                    },
                )
            await rec.flush()
            continue
        if isinstance(command, sv.AwaitApproval):
            rec.add("approval_requested", {"approvals": [a.model_dump(mode="json") for a in command.approvals]})
            state.status = "awaiting_approval"
            await rec.flush()
            ids = {a.id for a in command.approvals}
            decided = await ex.wait(_approvals_decided(ex, state, ids), spec_timeout(state, "approval"))
            state.status = "running"
            if not decided:
                sv.apply_signals(state, ex.signals, ex.now())
                sv.expire_approvals(state, ex.now())
                rec.add("approval_expired", {"approvals": sorted(ids)})
            continue
        if isinstance(command, sv.AwaitClarification):
            rec.add("clarification_requested", {"questions": command.questions})
            state.status = "awaiting_clarification"
            await rec.flush()
            seen = len(state.clarification_answers)
            await ex.wait(_answered(ex, seen), spec_timeout(state, "clarify"))
            state.status = "running"
            continue


def _approvals_decided(ex: Executor, state: TaskState, ids: set[str]) -> Callable[[], bool]:
    def check() -> bool:
        return state.cancel_requested or ex.signals.cancel or ids <= set(ex.signals.approvals)

    return check


def _answered(ex: Executor, seen: int) -> Callable[[], bool]:
    def check() -> bool:
        return ex.signals.cancel or ex.signals.clarification_declined or len(ex.signals.answers) > seen

    return check


def spec_timeout(state: TaskState, kind: str) -> float:
    return float(state.spec.budgets.wall_clock_s if kind == "clarify" else 24 * 3600)


def summarize(state: TaskState) -> dict[str, Any]:
    return {
        "task_id": state.spec.task_id,
        "outcome": state.outcome.value if state.outcome else None,
        "reason": state.outcome_reason,
        "nodes": [(n.id, n.status.value) for n in state.nodes],
        "failed_nodes": [n.id for n in state.nodes if n.status == NodeStatus.FAILED],
        "usage": state.usage.model_dump(),
        "delivery": state.delivery.model_dump() if state.delivery else None,
    }
