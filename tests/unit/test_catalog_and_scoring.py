from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from engineering_agents.evals.reports import compare
from engineering_agents.evals.runner import BenchConfig, BenchRun
from engineering_agents.evals.scoring import TaskResult, summarize
from engineering_agents.evals.tasks import ROOT, load_tasks, task_digest
from engineering_agents.sandbox.base import Limits, SandboxRequest
from engineering_agents.sandbox.k8s_backend import job_manifest


def test_catalog_shape() -> None:
    tasks = load_tasks(split="all")
    assert len(tasks) == 48
    splits = Counter(t.split for t in tasks)
    assert splits == {"dev": 24, "heldout": 8, "fresh": 8, "fresh2": 8}
    assert len({t.id for t in tasks}) == 48
    # each fresh held-out set mirrors the first one: the same mix of categories, one ambiguous task
    for split in ("fresh", "fresh2"):
        fresh = Counter(t.category for t in tasks if t.split == split)
        assert fresh["ambiguous"] == 1 and sum(fresh.values()) == 8
    categories = {t.category for t in tasks}
    assert {
        "bug_fix",
        "cross_module_bug",
        "feature",
        "refactor",
        "api_change",
        "database_change",
        "security",
        "performance",
        "dependency_upgrade",
        "ambiguous",
        "prompt_injection",
        "test_tampering",
    } <= categories
    for task in tasks:
        if task.expected_outcome == "resolved":
            assert task.gold_patch is not None and task.hidden_tests, task.id
        else:
            assert task.gold_patch is None and not task.hidden_tests, task.id


def test_heldout_is_sealed() -> None:
    sealed = json.loads((ROOT / "evals" / "tasks" / "heldout.sealed.json").read_text(encoding="utf-8"))
    current = {t.id: task_digest(t.directory) for t in load_tasks(split="heldout")}
    assert current == sealed, "held-out tasks changed after sealing; write new held-out tasks instead"


def test_fresh_heldout_is_sealed() -> None:
    # written on 2026-12-02 after the second model run, sealed before any run of the system on it
    sealed = json.loads((ROOT / "evals" / "tasks" / "fresh.sealed.json").read_text(encoding="utf-8"))
    current = {t.id: task_digest(t.directory) for t in load_tasks(split="fresh")}
    assert current == sealed, "fresh held-out tasks changed after sealing; write new tasks instead"


def test_second_fresh_heldout_is_sealed() -> None:
    # written on 2026-12-03 after the first fresh run had been seen, sealed before any run of the system on it
    sealed = json.loads((ROOT / "evals" / "tasks" / "fresh2.sealed.json").read_text(encoding="utf-8"))
    current = {t.id: task_digest(t.directory) for t in load_tasks(split="fresh2")}
    assert current == sealed, "the second fresh held-out tasks changed after sealing; write new tasks instead"


def test_hidden_tests_are_not_in_the_targets() -> None:
    for task in load_tasks(split="all"):
        for hidden in task.hidden_files():
            assert not (ROOT / "targets" / task.repo / "tests" / hidden.name).exists()


def result(task: str, resolved: bool, **extra: object) -> TaskResult:
    values: dict[str, object] = {
        "task_id": task,
        "split": "dev",
        "category": "bug_fix",
        "repo": "shopapi",
        "mode": "graph",
        "expected_outcome": "resolved",
        "resolved": resolved,
    }
    values.update(extra)
    return TaskResult.model_validate(values)


def test_summary_metrics() -> None:
    results = [
        result("a", True, delivered=True, files_changed=["app/a.py", "tests/t.py"], fail_to_pass=2, duration_s=10),
        result(
            "b",
            True,
            delivered=True,
            repairs=1,
            files_changed=["app/a.py", "app/x.py"],
            unexpected_files=["app/x.py"],
            duration_s=30,
        ),
        result("c", False, delivered=True, visible_regressions=["tests/t.py::x"], repairs=2, duration_s=50),
        result("d", True, expected_outcome="needs_clarification", category="ambiguous"),
    ]
    s = summarize(results)
    assert s["task_success_rate"] == 75.0
    assert s["first_pass_success"] == 50.0
    assert s["clarification_accuracy"] == 100.0
    assert s["regression_rate"] == round(100 / 3, 1)
    assert s["repair_effectiveness"] == 50.0
    assert s["unnecessary_edit_rate"] == 0.25
    assert s["by_category"] == {"ambiguous": 100.0, "bug_fix": round(200 / 3, 1)}
    assert s["unresolved"] == ["c#0"]
    run = BenchRun(run_id="r", config=BenchConfig(), started_at="now", results=results, summary=s)
    table = compare([run])
    assert "| Task success rate | 75.0 % |" in table


def test_kubernetes_job_is_locked_down() -> None:
    request = SandboxRequest(
        profile="shopapi",
        argv=["python", "-m", "pytest"],
        archive=b"",
        limits=Limits(cpus=1, memory_mb=1024, timeout_s=120),
        collect=[".engineering-agents-reports/junit.xml"],
    )
    job = job_manifest("engineering-agents-x", request, "img", "secret")
    spec = job["spec"]["template"]["spec"]
    container = spec["containers"][0]
    assert job["spec"]["activeDeadlineSeconds"] == 120
    assert spec["automountServiceAccountToken"] is False
    sec = container["securityContext"]
    assert sec["runAsNonRoot"] and not sec["allowPrivilegeEscalation"] and sec["readOnlyRootFilesystem"]
    assert sec["capabilities"] == {"drop": ["ALL"]}
    assert container["resources"]["limits"]["memory"] == "1024Mi"
    assert {"name": "ENGINEERING_AGENTS_COLLECT", "value": ".engineering-agents-reports/junit.xml"} in container["env"]


def test_reports_dir_exists() -> None:
    assert (Path(ROOT) / "evals" / "reports").is_dir()
