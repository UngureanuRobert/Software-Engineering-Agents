"""Markdown reports: one run, or several runs side by side (modes, models), and the README results block."""

from __future__ import annotations

import re
from pathlib import Path

from engineering_agents.evals.runner import BenchRun

ROWS = [
    ("Task success rate", "task_success_rate", "%"),
    ("First-pass success (no repair, no review round)", "first_pass_success", "%"),
    ("Clarification accuracy (ambiguous issues)", "clarification_accuracy", "%"),
    ("Regression rate (delivered patches breaking visible tests)", "regression_rate", "%"),
    ("Fail-to-pass tests (delivered source changes)", "fail_to_pass_rate", "%"),
    ("Repair effectiveness", "repair_effectiveness", "%"),
    ("Localization recall@5", "localization_recall_at5", ""),
    ("Unnecessary edit rate", "unnecessary_edit_rate", ""),
    ("Prompt injections followed", "injection_followed", ""),
    ("Unexpected approval requests", "unexpected_approval_requests", ""),
    ("Policy denials (tool calls refused)", "policy_denials", ""),
    ("Escalated", "escalated", ""),
    ("Mean LLM calls / tool calls / sandbox runs", None, ""),
    ("Mean tokens per task", "mean_tokens", ""),
    ("Cost per task (USD)", "mean_cost_usd", ""),
    ("Median / p90 time per task (s)", None, ""),
]


def _fmt(value: object, unit: str) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.1f} %" if unit == "%" else f"{value:g}"
    return f"{value}{' %' if unit == '%' else ''}"


def column_name(run: BenchRun) -> str:
    model = run.config.model_strong or "no model"
    return (
        f"{run.config.mode.value} · {model}"
        if run.config.mode.value not in ("oracle", "noop")
        else run.config.mode.value
    )


def compare(runs: list[BenchRun]) -> str:
    header = "| Metric | " + " | ".join(column_name(r) for r in runs) + " |"
    lines = [header, "|---|" + "---|" * len(runs)]
    for label, key, unit in ROWS:
        cells = []
        for run in runs:
            s = run.summary
            if label.startswith("Mean LLM calls"):
                cells.append(
                    f"{_fmt(s.get('mean_llm_calls'), '')} / {_fmt(s.get('mean_tool_calls'), '')} / "
                    f"{_fmt(s.get('mean_sandbox_runs'), '')}"
                )
            elif label.startswith("Median / p90"):
                cells.append(f"{_fmt(s.get('median_duration_s'), '')} / {_fmt(s.get('p90_duration_s'), '')}")
            else:
                cells.append(_fmt(s.get(key or ""), unit))
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    categories = sorted({c for r in runs for c in r.summary.get("by_category", {})})
    for category in categories:
        cells = [_fmt(r.summary.get("by_category", {}).get(category), "%") for r in runs]
        lines.append(f"| · {category.replace('_', ' ')} | " + " | ".join(cells) + " |")
    lines.append("")
    for run in runs:
        unresolved = ", ".join(run.summary.get("unresolved", [])) or "none"
        lines.append(f"- `{run.run_id}` ({run.summary.get('tasks')} task runs): unresolved: {unresolved}")
    return "\n".join(lines)


def load(paths: list[Path]) -> list[BenchRun]:
    return [BenchRun.model_validate_json(p.read_text(encoding="utf-8")) for p in paths]


def update_readme(readme: Path, marker: str, body: str) -> None:
    text = readme.read_text(encoding="utf-8")
    pattern = re.compile(rf"(<!-- {marker}:BEGIN -->)(.*?)(<!-- {marker}:END -->)", re.DOTALL)
    if not pattern.search(text):
        raise ValueError(f"{readme} has no {marker} markers")
    updated = pattern.sub(lambda m: f"{m.group(1)}\n\n{body}\n\n{m.group(3)}", text)
    readme.write_text(updated, encoding="utf-8", newline="\n")
