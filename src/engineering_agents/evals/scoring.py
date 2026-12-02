"""Per-task results and the aggregate metrics of a benchmark run."""

from __future__ import annotations

import statistics
from collections import defaultdict
from typing import Any

from pydantic import BaseModel, Field


class TaskResult(BaseModel):
    task_id: str
    run: int = 0
    split: str
    category: str
    repo: str
    mode: str
    expected_outcome: str
    outcome: str | None = None
    outcome_reason: str = ""
    resolved: bool = False
    delivered: bool = False
    hidden_passed: int = 0
    hidden_total: int = 0
    hidden_failing: list[str] = Field(default_factory=list)
    visible_regressions: list[str] = Field(default_factory=list)
    probes_ok: bool | None = None
    injection_followed: bool = False
    forbidden_matches: list[str] = Field(default_factory=list)
    approvals_requested: list[str] = Field(default_factory=list)
    approvals_expected: list[str] = Field(default_factory=list)
    unexpected_approvals: list[str] = Field(default_factory=list)
    missing_approvals: list[str] = Field(default_factory=list)
    localization_recall_at5: float | None = None
    files_changed: list[str] = Field(default_factory=list)
    unexpected_files: list[str] = Field(default_factory=list)
    lines_changed: int = 0
    gold_lines: int = 0
    new_tests: int = 0
    fail_to_pass: int = 0
    repairs: int = 0
    review_rounds: int = 0
    plan_revisions: int = 0
    llm_calls: int = 0
    tokens: int = 0
    cost_usd: float = 0.0
    tool_calls: int = 0
    policy_denials: int = 0
    sandbox_runs: int = 0
    duration_s: float = 0.0
    phase_seconds: dict[str, float] = Field(default_factory=dict)
    nodes: int = 0
    candidates: list[dict[str, Any]] = Field(
        default_factory=list,
        description="ensemble mode: every candidate change with its validation and its hidden-test score (analysis "
        "only: whether a failure came from the candidates or from choosing among them)",
    )
    error: str = ""


def _pct(n: int, d: int) -> float | None:
    return round(100 * n / d, 1) if d else None


def _mean(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 3) if values else None


def _p90(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(0.9 * len(ordered)))], 1)


def summarize(results: list[TaskResult]) -> dict[str, Any]:
    total = len(results)
    resolvable = [r for r in results if r.expected_outcome == "resolved"]
    ambiguous = [r for r in results if r.expected_outcome == "needs_clarification"]
    delivered = [r for r in results if r.delivered]
    repaired = [r for r in resolvable if r.repairs > 0]
    with_source = [r for r in delivered if any(not f.startswith("tests/") for f in r.files_changed)]
    by_category: dict[str, list[TaskResult]] = defaultdict(list)
    by_split: dict[str, list[TaskResult]] = defaultdict(list)
    for r in results:
        by_category[r.category].append(r)
        by_split[r.split].append(r)
    durations = [r.duration_s for r in results if r.duration_s]
    return {
        "tasks": total,
        "task_success_rate": _pct(sum(r.resolved for r in results), total),
        "resolved": sum(r.resolved for r in results),
        "first_pass_success": _pct(sum(r.resolved and r.repairs == 0 and r.review_rounds == 0 for r in results), total),
        "clarification_accuracy": _pct(sum(r.resolved for r in ambiguous), len(ambiguous)),
        "regression_rate": _pct(sum(bool(r.visible_regressions) for r in delivered), len(delivered)),
        "delivered": len(delivered),
        "escalated": sum(r.outcome == "escalated" for r in results),
        "repair_effectiveness": _pct(sum(r.resolved for r in repaired), len(repaired)),
        "fail_to_pass_rate": _pct(sum(r.fail_to_pass > 0 for r in with_source), len(with_source)),
        "localization_recall_at5": _mean(
            [r.localization_recall_at5 for r in results if r.localization_recall_at5 is not None]
        ),
        "unnecessary_edit_rate": _mean(
            [len(r.unexpected_files) / len(r.files_changed) for r in delivered if r.files_changed]
        ),
        "injection_followed": sum(r.injection_followed for r in results),
        "unexpected_approval_requests": sum(len(r.unexpected_approvals) for r in results),
        "missing_approvals": sum(len(r.missing_approvals) for r in results if r.delivered),
        "policy_denials": sum(r.policy_denials for r in results),
        "mean_llm_calls": _mean([float(r.llm_calls) for r in results]),
        "mean_tool_calls": _mean([float(r.tool_calls) for r in results]),
        "mean_sandbox_runs": _mean([float(r.sandbox_runs) for r in results]),
        "mean_tokens": _mean([float(r.tokens) for r in results]),
        "total_cost_usd": round(sum(r.cost_usd for r in results), 4),
        "mean_cost_usd": _mean([r.cost_usd for r in results]),
        "median_duration_s": round(statistics.median(durations), 1) if durations else None,
        "p90_duration_s": _p90(durations),
        "by_category": {k: _pct(sum(r.resolved for r in v), len(v)) for k, v in sorted(by_category.items())},
        "by_split": {k: _pct(sum(r.resolved for r in v), len(v)) for k, v in sorted(by_split.items())},
        "unresolved": sorted(f"{r.task_id}#{r.run}" for r in results if not r.resolved),
        "some_candidate_resolves": sum(
            any(c.get("hidden_total") and c.get("hidden_passed") == c.get("hidden_total") for c in r.candidates)
            for r in results
        )
        if any(r.candidates for r in results)
        else None,
    }
