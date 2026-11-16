"""End to end on the local engine with the local sandbox: oracle, noop, a clarification task and the scripted
graph scenario with a repair loop, each evaluated by the benchmark's independent hidden tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from engineering_agents.config import Settings
from engineering_agents.domain.models import Mode, NodeKind, Outcome
from engineering_agents.engine.local import LocalEngine
from engineering_agents.engine.runtime import build_runtime
from engineering_agents.evals.runner import BenchConfig, LocalDriver, run_benchmark
from engineering_agents.evals.scripted import coupon_repair_scenario
from engineering_agents.llm.fake import ScriptedProvider
from engineering_agents.sandbox.local import LocalBackend

pytestmark = pytest.mark.slow


def runtime_for(tmp_path: Path, provider=None):  # type: ignore[no-untyped-def]
    settings = Settings(data_dir=tmp_path / "data", sandbox_backend="local")
    return build_runtime(settings, provider=provider or ScriptedProvider(), sandbox=LocalBackend(allow=True))


async def bench(tmp_path: Path, mode: Mode, ids: list[str], provider=None):  # type: ignore[no-untyped-def]
    rt = runtime_for(tmp_path, provider)
    config = BenchConfig(suite="all", ids=ids, mode=mode, concurrency=len(ids))
    return await run_benchmark(
        config,
        driver=LocalDriver(LocalEngine(rt), poll_s=0.2),
        store=rt.store,
        sandbox=rt.sandbox,
        output=tmp_path / "run.json",
        progress=lambda _: None,
    )


async def test_oracle_resolves_and_noop_does_not(tmp_path: Path) -> None:
    ids = ["ledger-csv-export-quoting", "shopapi-loyalty-discount"]
    oracle = await bench(tmp_path / "oracle", Mode.ORACLE, ids)
    assert {r.task_id: r.resolved for r in oracle.results} == {i: True for i in ids}
    noop = await bench(tmp_path / "noop", Mode.NOOP, ["ledger-csv-export-quoting"])
    assert noop.results[0].delivered and not noop.results[0].resolved
    assert noop.results[0].hidden_passed < noop.results[0].hidden_total


async def test_scripted_graph_scenario_with_repair(tmp_path: Path) -> None:
    run = await bench(tmp_path, Mode.GRAPH, ["shopapi-coupon-max-redemptions"], coupon_repair_scenario())
    result = run.results[0]
    assert result.outcome == Outcome.DELIVERED.value, result.outcome_reason
    assert result.resolved, result.hidden_failing
    assert result.repairs == 1 and result.fail_to_pass >= 1
    assert result.localization_recall_at5 == 1.0
    assert result.unexpected_files == []


async def test_events_and_state_are_projected(tmp_path: Path) -> None:
    from engineering_agents.domain.models import TaskSpecInput
    from engineering_agents.evals.targets import build_task_repository
    from engineering_agents.evals.tasks import load_tasks

    rt = runtime_for(tmp_path)
    task = load_tasks(ids=["ledger-tax-exemption-region-case"], split="all")[0]
    build_task_repository(task, rt.store.root, tmp_path / "scratch")
    spec = TaskSpecInput(
        task_id="proj-1",
        repo=task.id,
        issue=task.issue,
        mode=Mode.ORACLE,
        profile=task.repo,
        oracle_patch=task.gold_patch.read_text(encoding="utf-8"),
    )  # type: ignore[union-attr]
    state = await LocalEngine(rt).run(spec)
    assert state.outcome == Outcome.DELIVERED
    events = rt.events.events("proj-1")  # type: ignore[attr-defined]
    seqs = [e["seq"] for e in events]
    assert seqs == sorted(seqs) and len(seqs) == len(set(seqs))
    assert events[0]["type"] == "task_started" and events[-1]["type"] == "task_finished"
    assert [n.kind for n in state.nodes] == [
        NodeKind.BASELINE,
        NodeKind.ORACLE,
        NodeKind.VALIDATE,
        NodeKind.FULL_VALIDATION,
        NodeKind.DELIVER,
    ]
