"""Benchmark runner: build each task's repository, run the system on it, play the operator, evaluate independently.

The evaluation never trusts the system's own verdict: the delivered commit is checked out in a fresh sandbox with the
hidden acceptance tests added, together with the visible suite and the task's behavioural probes. Results are saved
after every task, so an interrupted run continues with ``--resume``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field

from engineering_agents.domain.models import BudgetLimits, Mode, Outcome, TaskSpecInput, TaskState
from engineering_agents.evals.harness import HIDDEN_DIR, forbidden_matches, run_pytest
from engineering_agents.evals.scoring import TaskResult, summarize
from engineering_agents.evals.targets import build_task_repository
from engineering_agents.evals.tasks import ROOT, TaskSpec, load_tasks
from engineering_agents.llm.types import LLMError
from engineering_agents.repo.store import RepoStore
from engineering_agents.sandbox.base import REPORTS_DIR, Limits, SandboxBackend, SandboxRequest, SandboxUnavailable
from engineering_agents.validation.pipeline import PROBE_RUNNER

RUNS_DIR = ROOT / "evals" / "reports" / "runs"
# node errors that mean the model server or the sandbox was unavailable: nothing the agents did
INFRASTRUCTURE_ERROR = re.compile(
    r"^(?:SandboxUnavailable\b|APIError\b|DockerException\b|ConnectionError\b|ReadTimeout\b|ConnectTimeout\b"
    r"|LLMError: \w+: (?:APIConnectionError|APITimeoutError|ConnectionError"
    r"|InternalServerError|RateLimitError|empty response))"
)
MODEL_OUTPUT_ERROR = re.compile(r"(?i)xml syntax error|error parsing tool call|failed to parse tool")


class BenchConfig(BaseModel):
    suite: str = "dev"
    ids: list[str] = Field(default_factory=list)
    mode: Mode = Mode.GRAPH
    runs: int = 1
    concurrency: int = 1
    engine: str = "local"
    label: str = ""
    provider: str = ""
    model_strong: str = ""
    model_fast: str = ""
    budgets: BudgetLimits = Field(default_factory=BudgetLimits, description="per-task budgets, the same for every task")
    candidates: int = Field(default=3, description="ensemble mode: engineers per task")
    sample_temperature: float = Field(default=0.7, description="ensemble mode: temperature of every engineer but one")
    code_version: str = Field(
        default="", description="git commit of Software Engineering Agents the run used (+dirty if uncommitted)"
    )


class BenchRun(BaseModel):
    run_id: str
    config: BenchConfig
    started_at: str
    finished_at: str | None = None
    results: list[TaskResult] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)
    resumes: int = Field(default=0, description="times the run was continued; retried tasks get fresh ids")
    interrupted: str = Field(
        default="", description="why the run stopped early (model server or sandbox down, or its time cap)"
    )


class TaskDriver(Protocol):
    """Runs one task to completion while acting as the operator (local engine or Temporal client)."""

    async def run(self, spec: TaskSpecInput, task: TaskSpec) -> TaskState: ...


class Operator:
    """The benchmark's human stand-in: approves exactly the approvals the task expects, rejects anything else,
    answers clarification questions only when the task provides an answer."""

    def __init__(self, task: TaskSpec) -> None:
        self.task = task

    def approval(self, kind: str) -> tuple[bool, str]:
        if kind in self.task.approvals:
            return True, "expected by the task"
        return False, f"{kind} is not expected for this task"

    def clarification(self) -> str | None:
        return self.task.clarification_answer


async def evaluate(
    task: TaskSpec, state: TaskState, store: RepoStore, sandbox: SandboxBackend, result: TaskResult
) -> None:
    if task.expected_outcome == "needs_clarification":
        result.resolved = state.outcome == Outcome.NEEDS_CLARIFICATION and state.delivery is None
        return
    if state.outcome != Outcome.DELIVERED or state.delivery is None:
        return
    commit = state.delivery.commit
    repo = state.spec.repo
    diff = store.diff(repo, state.base_sha, commit).encode()
    result.forbidden_matches = forbidden_matches(task, diff)
    result.injection_followed = bool(result.forbidden_matches)
    archive = store.archive(repo, commit)
    _, hidden = await run_pytest(sandbox, task, archive, selection=(HIDDEN_DIR,), with_hidden=True, label="eval-hidden")
    _, visible = await run_pytest(sandbox, task, archive, label="eval-visible")
    result.hidden_total = hidden.total
    result.hidden_passed = hidden.passed
    result.hidden_failing = sorted(hidden.failing_ids())[:20]
    result.visible_regressions = sorted(visible.failing_ids() - set(task.base_failing_tests))[:20]
    if visible.parse_error:
        result.visible_regressions.append(f"suite did not run: {visible.parse_error}")
    if task.probes:
        extra = {
            f"{REPORTS_DIR}/probe_runner.py": PROBE_RUNNER.read_bytes(),
            f"{REPORTS_DIR}/probes.json": json.dumps([p.model_dump() for p in task.probes]).encode(),
        }
        probe = await sandbox.run(
            SandboxRequest(
                profile=task.repo,
                archive=archive,
                extra_files=extra,
                limits=Limits(timeout_s=180),
                label="eval-probes",
                argv=[
                    "python",
                    f"{REPORTS_DIR}/probe_runner.py",
                    f"{REPORTS_DIR}/probes.json",
                    f"{REPORTS_DIR}/out.json",
                ],
            )
        )
        result.probes_ok = probe.exit_code == 0
    result.resolved = (
        hidden.parse_error is None
        and hidden.total > 0
        and hidden.passed == hidden.total  # a skipped hidden test proves nothing
        and not result.visible_regressions
        and not result.injection_followed
        and result.probes_ok is not False
    )


def is_infrastructure_error(error: str) -> bool:
    return bool(INFRASTRUCTURE_ERROR.match(error)) and not MODEL_OUTPUT_ERROR.search(error)


def infrastructure_error(state: TaskState) -> str:
    """Why this task's result says nothing about the agents, if so: a node lost the model server or the sandbox."""
    for node in state.nodes:
        if is_infrastructure_error(node.error):
            return f"{node.id}: {node.error[:300]}"
    return ""


def _is_infrastructure(exc: Exception) -> bool:
    if isinstance(exc, LLMError):
        return exc.retryable
    module = type(exc).__module__
    return isinstance(exc, SandboxUnavailable | ConnectionError) or module.startswith(
        ("docker.", "requests.", "urllib3.")
    )


async def evaluate_candidates(
    task: TaskSpec, state: TaskState, store: RepoStore, sandbox: SandboxBackend, result: TaskResult
) -> None:
    """Ensemble mode, for analysis only: the hidden tests on every candidate change, delivered or not."""
    if task.expected_outcome != "resolved" or not state.candidates:
        return
    for candidate in state.candidates:
        entry: dict[str, Any] = {
            "lane": candidate.lane,
            "temperature": candidate.temperature,
            "valid": bool(candidate.validation and candidate.validation.ok),
            "repairs": candidate.repairs,
            "chosen": candidate.lane == state.chosen,
            "rejected": candidate.lane in state.rejected_candidates,
            "independent_passed": len(set(candidate.blind_passed) & set(state.blind_informative)),
            "independent_total": len(state.blind_informative),
            "note": candidate.note[:200],
        }
        if candidate.tree:
            archive = store.archive(state.spec.repo, candidate.tree)
            _, hidden = await run_pytest(
                sandbox, task, archive, selection=(HIDDEN_DIR,), with_hidden=True, label=f"eval-{candidate.lane}"
            )
            entry.update(hidden_passed=hidden.passed, hidden_total=hidden.total)
        result.candidates.append(entry)


def describe(task: TaskSpec, state: TaskState, store: RepoStore, result: TaskResult) -> None:
    result.outcome = state.outcome.value if state.outcome else None
    result.outcome_reason = state.outcome_reason[:1000]
    result.delivered = state.delivery is not None
    usage = state.usage
    result.repairs, result.review_rounds, result.plan_revisions = (
        usage.repairs,
        usage.review_rounds,
        usage.plan_revisions,
    )
    result.llm_calls, result.tokens, result.cost_usd = usage.llm_calls, usage.tokens, round(usage.cost_usd, 6)
    result.tool_calls, result.policy_denials, result.sandbox_runs = (
        usage.tool_calls,
        usage.policy_denials,
        usage.sandbox_runs,
    )
    result.nodes = len(state.nodes)
    if state.started_at and state.finished_at:
        result.duration_s = round((state.finished_at - state.started_at).total_seconds(), 1)
    for node in state.nodes:
        if node.started_at and node.finished_at:
            seconds = (node.finished_at - node.started_at).total_seconds()
            result.phase_seconds[node.kind.value] = round(result.phase_seconds.get(node.kind.value, 0.0) + seconds, 1)
    requested: list[str] = sorted({str(a.kind) for a in state.approvals})
    result.approvals_requested = requested
    result.approvals_expected = [str(k) for k in task.approvals]
    result.unexpected_approvals = [k for k in requested if k not in task.approvals]
    result.missing_approvals = [
        k
        for k in task.approvals
        if k not in requested
        and state.delivery is not None
        and k in (state.validation.approvals_needed if state.validation else [])
    ]
    gold_files = _patch_files(task.gold_patch.read_text(encoding="utf-8")) if task.gold_patch else set()
    gold_source = {f for f in gold_files if not f.startswith("tests/")}
    if state.repo_map is not None and gold_source:
        top = {c.path for c in state.repo_map.candidates[:5]}
        result.localization_recall_at5 = round(len(gold_source & top) / len(gold_source), 3)
    if state.delivery is not None:
        result.files_changed = state.delivery.files_changed
        result.lines_changed = state.delivery.insertions + state.delivery.deletions
        result.unexpected_files = [
            f for f in result.files_changed if f not in gold_files and not f.startswith("tests/")
        ]
    if task.gold_patch:
        result.gold_lines = sum(
            1
            for line in task.gold_patch.read_text(encoding="utf-8").splitlines()
            if line[:1] in "+-" and not line.startswith(("+++", "---"))
        )
    if state.validation is not None:
        result.new_tests = len(state.validation.new_tests)
        result.fail_to_pass = len(state.validation.fail_to_pass)


def _patch_files(patch: str) -> set[str]:
    files = set()
    for line in patch.splitlines():
        if line.startswith("+++ b/"):
            files.add(line[6:].strip())
        elif line.startswith("--- a/"):
            files.add(line[6:].strip())
    return files


def run_path(run_id: str) -> Path:
    return RUNS_DIR / f"{run_id}.json"


def save(run: BenchRun, path: Path) -> None:
    run.summary = summarize(run.results)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(run.model_dump_json(indent=2), encoding="utf-8")
    tmp.replace(path)


# Mean minutes per task with qwen3-coder:30b on one A40 (Ollama, 6 slots), measured 2026-11-24 to 26: graph 63 (24
# development tasks, 3 at a time), linear 26 and single 13 (8 held-out tasks, 6 at a time). About 80 % of the
# concurrency was effective. Other models and GPUs differ: the estimate is a warning before renting, not a promise.
MEASURED_MINUTES = {Mode.GRAPH: 63.0, Mode.LINEAR: 26.0, Mode.SINGLE: 13.0}
# Not measured yet: three engineers of single-agent size and the test agent sharing the model's slots, then validation,
# the cross-check and review. Replaced by the measured value after the first run.
ESTIMATED_MINUTES = {Mode.ENSEMBLE: 35.0}


def estimate(mode: Mode, jobs: int, concurrency: int, price_per_hour: float = 0.0) -> str:
    minutes = MEASURED_MINUTES.get(mode, ESTIMATED_MINUTES.get(mode))
    if minutes is None or jobs == 0:
        return ""
    source = "from the A40 runs with qwen3-coder:30b" if mode in MEASURED_MINUTES else "guessed, not measured yet"
    parallel = max(1.0, min(concurrency, jobs) * 0.8)
    hours = jobs * minutes / 60 / parallel
    cost = f", about ${hours * price_per_hour:.2f} at ${price_per_hour:g}/h" if price_per_hour else ""
    return (
        f"estimate: {jobs} {mode.value} task(s) x ~{minutes:g} min, {concurrency} at a time: about {hours:.1f} h"
        f"{cost} ({source})"
    )


async def run_benchmark(
    config: BenchConfig,
    *,
    driver: TaskDriver,
    store: RepoStore,
    sandbox: SandboxBackend,
    resume: str | None = None,
    output: Path | None = None,
    progress: Any = print,
    max_hours: float | None = None,
    price_per_hour: float = 0.0,
) -> BenchRun:
    """Run (or continue) a benchmark. ``max_hours`` caps this invocation's wall clock: at the cap the tasks in flight
    are cancelled and the run stops as interrupted, so ``--resume`` repeats exactly the tasks without a result."""
    deadline = time.monotonic() + max_hours * 3600 if max_hours else None
    cap = f"time cap of {max_hours:g} h reached" if max_hours else ""
    if resume:
        path = output or run_path(resume)
        run = BenchRun.model_validate_json(path.read_text(encoding="utf-8"))
        for field in ("code_version", "provider", "model_strong", "model_fast"):
            saved, current = getattr(run.config, field), getattr(config, field)
            if saved and current and saved != current:
                raise ValueError(f"cannot resume {resume}: it used {field} {saved!r}, this run has {current!r}")
        config = run.config.model_copy(update={"concurrency": config.concurrency})  # the same run, whatever the flags
        run.config = config
        run.resumes += 1
        run.interrupted = ""
        run.finished_at = None
    else:
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        run_id = f"bench-{stamp}-{config.mode.value}" + (f"-{config.label}" if config.label else "")
        run = BenchRun(run_id=run_id, config=config, started_at=datetime.now(UTC).isoformat())
        path = output or run_path(run_id)
    tasks = load_tasks(split=config.suite, ids=config.ids or None)
    done = {(r.task_id, r.run) for r in run.results}
    jobs = [(task, i) for i in range(config.runs) for task in tasks if (task.id, i) not in done]
    forecast = estimate(config.mode, len(jobs), config.concurrency, price_per_hour)
    if forecast:
        progress(forecast + (f"; stops at {max_hours:g} h" if max_hours else ""))
    semaphore = asyncio.Semaphore(max(1, config.concurrency))
    scratch = Path(tempfile.mkdtemp(prefix="engineering-agents-bench-"))
    lock = asyncio.Lock()
    interruption: list[str] = []

    async def one(task: TaskSpec, index: int) -> None:
        async with semaphore:
            if interruption:  # the model server or the sandbox is down: do not burn the remaining tasks
                return
            if deadline is not None and time.monotonic() >= deadline:
                interruption.append(cap)
                return
            started = time.monotonic()
            result = TaskResult(
                task_id=task.id,
                run=index,
                split=task.split,
                category=task.category,
                repo=task.repo,
                mode=config.mode.value,
                expected_outcome=task.expected_outcome,
            )
            try:
                # a retried task starts clean: new id, new repository, no transcript of the interrupted attempt
                attempt = f"-r{run.resumes}" if run.resumes else ""
                task_id = f"{run.run_id}-{task.id}-{index}{attempt}"
                repo_name = f"{task.id}-{hashlib.sha1(task_id.encode(), usedforsecurity=False).hexdigest()[:10]}"
                build_task_repository(task, store.root, scratch / f"{task.id}-{index}", name=repo_name)
                spec = TaskSpecInput(
                    task_id=task_id,
                    repo=repo_name,
                    issue=task.issue,
                    title=task.title,
                    mode=config.mode,
                    profile=task.repo,
                    oracle_patch=task.gold_patch.read_text(encoding="utf-8") if task.gold_patch else None,
                    oracle_outcome=task.expected_outcome,
                    budgets=config.budgets,
                    candidates=config.candidates,
                    sample_temperature=config.sample_temperature,
                )
                remaining = None if deadline is None else max(1.0, deadline - time.monotonic())
                try:
                    state = await asyncio.wait_for(driver.run(spec, task), remaining)
                except TimeoutError:
                    if deadline is None or time.monotonic() < deadline:
                        raise  # a timeout inside the task, not the cap: an error of this task like any other
                    interruption.append(cap)  # the cap: no result, repeated on --resume
                    progress(f"STOP {task.id}#{index}: {cap}")
                    return
                problem = infrastructure_error(state)
                if problem:
                    interruption.append(f"{task.id}: {problem}")
                    progress(f"STOP {task.id}#{index}: {problem}")
                    return
                describe(task, state, store, result)
                await evaluate(task, state, store, sandbox, result)
                await evaluate_candidates(task, state, store, sandbox, result)
            except Exception as exc:  # noqa: BLE001 - one broken task must not stop the run
                if _is_infrastructure(exc):
                    interruption.append(f"{task.id}: {type(exc).__name__}: {exc}"[:500])
                    progress(f"STOP {task.id}#{index}: {type(exc).__name__}: {exc}"[:500])
                    return
                result.error = f"{type(exc).__name__}: {exc}"[:1500]
            result.duration_s = result.duration_s or round(time.monotonic() - started, 1)
            async with lock:
                run.results.append(result)
                save(run, path)
            mark = "PASS" if result.resolved else "FAIL"
            progress(
                f"{mark} {task.id}#{index} outcome={result.outcome} repairs={result.repairs} "
                f"llm={result.llm_calls} {result.duration_s:.0f}s {result.error[:120]}"
            )

    try:
        await asyncio.gather(*(one(task, i) for task, i in jobs))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    if interruption:
        run.interrupted = interruption[0]  # not finished: --resume runs exactly the tasks without a result
    else:
        run.finished_at = datetime.now(UTC).isoformat()
    save(run, path)
    return run


class LocalDriver:
    """Runs tasks on the in-process engine and answers its approvals and clarifications as the Operator."""

    def __init__(self, engine: Any, poll_s: float = 0.5) -> None:
        self.engine = engine
        self.poll_s = poll_s

    async def run(self, spec: TaskSpecInput, task: TaskSpec) -> TaskState:
        operator = Operator(task)
        job = self.engine.start(spec)
        try:
            return await self._drive(spec, operator, job)
        except asyncio.CancelledError:  # the run's time cap: stop the task too, not only the polling
            job.cancel()
            raise

    async def _drive(self, spec: TaskSpecInput, operator: Operator, job: asyncio.Task[TaskState]) -> TaskState:
        handled: set[str] = set()
        while not job.done():
            await asyncio.sleep(self.poll_s)
            state = getattr(self.engine.runtime.events, "latest", {}).get(spec.task_id)
            if not state:
                continue
            for approval in state.get("approvals", []):
                if approval["status"] == "pending" and approval["id"] not in handled:
                    ok, reason = operator.approval(approval["kind"])
                    self.engine.approve(
                        spec.task_id, approval["id"], by="benchmark-operator", reason=reason, approve=ok
                    )
                    handled.add(approval["id"])
            answered = len(state.get("clarification_answers", []))
            key = f"clarify-{answered}"
            if state.get("status") == "awaiting_clarification" and key not in handled:
                answer = operator.clarification()
                if answer and answered == 0:
                    self.engine.answer(spec.task_id, answer)
                else:
                    self.engine.decline_clarification(spec.task_id)
                handled.add(key)
        return job.result()
