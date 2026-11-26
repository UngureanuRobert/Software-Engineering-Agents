"""The intake alone on the development tasks: does it ask the requester exactly when the issue needs it?

A full benchmark run spends one to two hours of model time per graph task; whether a task stops for a clarification
is decided by its first node. This check runs only that node (the real agent, tools, prompt and the orchestrator's
clarification policy) on every development task, a few minutes with a local model. Held-out tasks are not offered:
the intake is tuned on development tasks only.
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from engineering_agents.agents.loop import Ack
from engineering_agents.domain.models import BudgetLimits, Mode, NodeKind, NodeStatus, TaskSpecInput, TaskState
from engineering_agents.engine.activities import Activities
from engineering_agents.engine.local import LocalExecutor
from engineering_agents.engine.messages import CleanupIn
from engineering_agents.engine.nodes import run_node
from engineering_agents.engine.runtime import Runtime
from engineering_agents.evals.targets import build_task_repository
from engineering_agents.evals.tasks import ROOT, TaskSpec, load_tasks
from engineering_agents.orchestrator import supervisor as sv


class IntakeResult(BaseModel):
    task_id: str
    expected: str
    model_asked: bool = Field(default=False, description="the agent's own answer, before the clarification policy")
    asked: bool = False
    correct: bool = False
    questions: list[str] = Field(default_factory=list)
    not_asked: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    llm_calls: int = 0
    seconds: float = 0.0
    error: str = ""


class IntakeRun(BaseModel):
    run_id: str
    model: str = ""
    code_version: str = ""
    started_at: str
    results: list[IntakeResult] = Field(default_factory=list)

    @property
    def summary(self) -> dict[str, Any]:
        ambiguous = [r for r in self.results if r.expected == "needs_clarification" and not r.error]
        clear = [r for r in self.results if r.expected != "needs_clarification" and not r.error]
        return {
            "tasks": len(self.results),
            "errors": sum(1 for r in self.results if r.error),
            "asked_on_ambiguous": f"{sum(r.asked for r in ambiguous)}/{len(ambiguous)}",
            "asked_on_clear": f"{sum(r.asked for r in clear)}/{len(clear)}",
            "model_asked_on_clear": f"{sum(r.model_asked for r in clear)}/{len(clear)}",
            "questions_not_asked": sum(len(r.not_asked) for r in self.results),
            "llm_calls": sum(r.llm_calls for r in self.results),
        }


def intake_run_path(run_id: str) -> Path:
    return ROOT / "evals" / "reports" / "runs" / f"{run_id}.json"


async def _one(runtime: Runtime, task: TaskSpec, run_id: str, scratch: Path) -> IntakeResult:
    result = IntakeResult(task_id=task.id, expected=task.expected_outcome)
    started = time.monotonic()
    task_id = f"{run_id}-{task.id}"
    repo = f"{task.id}-{hashlib.sha1(task_id.encode(), usedforsecurity=False).hexdigest()[:10]}"
    executor = LocalExecutor(Activities(runtime))
    try:
        build_task_repository(task, runtime.store.root, scratch / task.id, name=repo)
        spec = TaskSpecInput(
            task_id=task_id,
            repo=repo,
            issue=task.issue,
            title=task.title,
            mode=Mode.GRAPH,
            profile=task.repo,
            budgets=BudgetLimits(),
        )
        base = runtime.store.resolve(repo, spec.base_ref)
        state = TaskState(spec=spec, base_sha=base, head=base)
        sv.start(state, executor.now())
        node = state.nodes_of(NodeKind.INTAKE)[0]
        sv.mark_running(state, [node], executor.now())
        outcome = await run_node(executor, state, node)
        events = sv.apply(state, outcome, executor.now())
        result.llm_calls = outcome.usage.llm_calls
        if node.status != NodeStatus.SUCCEEDED or state.intake is None:
            result.error = (outcome.error or "the intake did not finish")[:500]
        else:
            result.model_asked = bool(outcome.output.get("intake", {}).get("needs_clarification"))
            result.asked = state.intake.needs_clarification
            result.questions = list(state.intake.questions)
            result.assumptions = list(state.intake.assumptions)
            for event in events:
                questions = event.payload.get("questions")
                if event.type == "clarification_not_asked" and isinstance(questions, list):
                    result.not_asked += [str(q) for q in questions]
            result.correct = result.asked == (task.expected_outcome == "needs_clarification")
        await executor.call("cleanup", CleanupIn(task_id=task_id, repo=repo), Ack)
    except Exception as exc:  # noqa: BLE001 - one broken task must not stop the check
        result.error = f"{type(exc).__name__}: {exc}"[:500]
    result.seconds = round(time.monotonic() - started, 1)
    return result


async def run_intake_check(
    runtime: Runtime,
    *,
    ids: list[str] | None = None,
    concurrency: int = 1,
    label: str = "",
    model: str = "",
    code_version: str = "",
    output: Path | None = None,
    progress: Any = print,
) -> IntakeRun:
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    run = IntakeRun(
        run_id=f"intake-{stamp}" + (f"-{label}" if label else ""),
        model=model,
        code_version=code_version,
        started_at=datetime.now(UTC).isoformat(),
    )
    tasks = load_tasks(split="dev", ids=ids or None)
    semaphore = asyncio.Semaphore(max(1, concurrency))
    scratch = Path(tempfile.mkdtemp(prefix="engineering-agents-intake-"))

    async def one(task: TaskSpec) -> None:
        async with semaphore:
            result = await _one(runtime, task, run.run_id, scratch)
        run.results.append(result)
        mark = "OK  " if result.correct else ("ERR " if result.error else "MISS")
        what = "asked" if result.asked else "proceeded"
        progress(f"{mark} {task.id} expected={task.expected_outcome} {what} llm={result.llm_calls} {result.error}")
        for question in result.questions:
            progress(f"       asked: {question}")
        for question in result.not_asked:
            progress(f"       not asked: {question}")

    try:
        await asyncio.gather(*(one(task) for task in tasks))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    run.results.sort(key=lambda r: r.task_id)
    path = output or intake_run_path(run.run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(run.model_dump_json(indent=2), encoding="utf-8")
    return run
