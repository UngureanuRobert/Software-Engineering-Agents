"""Review benchmark: proposed changes with known, seeded defects (and clean ones), judged by the Review and Security
agents exactly as in the pipeline: same prompts, same evidence (a real validation run in the sandbox), same code path.

Each case starts from a development task (never a held-out one): its base tree, optionally the reference fix, then
a few exact edits. A seeded defect is *found* when the judge does not approve and one of its blocker/major findings
points at the defect (same file, and the line within a few lines or the expected category).

Judges: ``reviewer``, ``security``, ``combined`` (the stricter verdict of the two, all findings) and
``deterministic`` (no model: failing tests, blocking diff flags, static findings, scanner hits, missing
fail-to-pass test).
"""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from engineering_agents.config import ROOT
from engineering_agents.domain.models import (
    AGENT_FOR_NODE,
    Criterion,
    Intake,
    Mode,
    Node,
    NodeKind,
    ReviewFinding,
    ReviewVerdict,
    TaskSpecInput,
    TaskState,
)
from engineering_agents.engine.activities import Activities
from engineering_agents.engine.local import LocalExecutor
from engineering_agents.engine.messages import ChangeContextIn, ChecksIn
from engineering_agents.engine.nodes import run_node
from engineering_agents.engine.runtime import Runtime
from engineering_agents.evals.runner import RUNS_DIR, is_infrastructure_error
from engineering_agents.evals.targets import materialize
from engineering_agents.evals.tasks import TaskSpec, load_tasks
from engineering_agents.repo.gitutil import Git, apply_patch, init_bare, remove_tree, snapshot_directory
from engineering_agents.validation.pipeline import run_checks

CASES_DIR = ROOT / "evals" / "review_cases"
JUDGES = ("reviewer", "security", "combined", "deterministic")
LLM_JUDGES = {"reviewer": NodeKind.REVIEW, "security": NodeKind.SECURITY_REVIEW}
BLOCKING = ("blocker", "major")
LINE_TOLERANCE = 8
TASK_KINDS = set(Intake.model_fields["task_kind"].annotation.__args__)  # type: ignore[union-attr]


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str
    find: str
    replace: str


class Defect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: Literal["logic", "scope", "missing_criterion", "tests", "security"]
    files: list[str]
    anchor: str = Field(description="text on the defect's line in the proposed version")
    accept: list[str] = Field(default_factory=list, description="finding categories that count as naming it")


class ReviewCase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{2,80}$")
    task: str
    kind: Literal["clean", "defective"]
    start: Literal["gold", "base"] = "gold"
    title: str
    note: str = ""
    edits: list[Edit] = Field(default_factory=list)
    defects: list[Defect] = Field(default_factory=list)


class Judgement(BaseModel):
    verdict: str | None = None
    findings: list[ReviewFinding] = Field(default_factory=list)
    blocking: int = 0
    matched_findings: int = 0
    located: bool = False
    correct: bool = False
    error: str = ""
    reasons: list[str] = Field(default_factory=list)


class CaseResult(BaseModel):
    case_id: str
    task: str
    kind: str
    categories: list[str]
    validation_ok: bool
    failing_tests: list[str]
    fail_to_pass: list[str]
    diff_flags: list[str]
    static_findings: list[str]
    scanner: str
    defect_lines: dict[str, int]
    judgements: dict[str, Judgement]
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0


def load_cases(ids: list[str] | None = None, root: Path = CASES_DIR) -> list[ReviewCase]:
    cases = []
    for path in sorted(root.glob("*.yaml")):
        case = ReviewCase.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        if case.id != path.stem:
            raise ValueError(f"{path.name}: id {case.id!r} does not match the file name")
        if (case.kind == "defective") != bool(case.defects):
            raise ValueError(f"{case.id}: defective cases need defects, clean cases none")
        if not ids or case.id in ids:
            cases.append(case)
    if ids and len(cases) != len(set(ids)):
        raise ValueError(f"unknown review cases: {sorted(set(ids) - {c.id for c in cases})}")
    return cases


# ---- building the proposed change -----------------------------------------------------------------------------------


class BuiltCase(BaseModel):
    case: ReviewCase
    repo: str
    base: str
    head: str
    defect_lines: dict[str, int]


def apply_edit(directory: Path, edit: Edit) -> None:
    path = directory / edit.path
    text = path.read_text(encoding="utf-8")
    count = text.count(edit.find)
    if count != 1:
        raise ValueError(f"edit on {edit.path}: the text to replace occurs {count} times (must be exactly once)")
    path.write_text(text.replace(edit.find, edit.replace), encoding="utf-8", newline="\n")


def build_case(case: ReviewCase, task: TaskSpec, store_root: Path, scratch: Path, *, repo: str) -> BuiltCase:
    tree_dir = materialize(task.repo, scratch / f"{case.id}-tree", base_patch=task.base_patch)
    git_dir = store_root / f"{repo}.git"
    remove_tree(git_dir)
    init_bare(git_dir)
    git = Git(git_dir=git_dir)
    base, _ = snapshot_directory(git_dir, tree_dir, f"Import {task.repo} for review case {case.id}")
    git.run("update-ref", "refs/heads/main", base)
    git.run("symbolic-ref", "HEAD", "refs/heads/main")
    if case.start == "gold":
        if task.gold_patch is None:
            raise ValueError(f"{case.id}: task {task.id} has no reference patch")
        apply_patch(tree_dir, task.gold_patch)
    for edit in case.edits:
        apply_edit(tree_dir, edit)
    head, _ = snapshot_directory(git_dir, tree_dir, f"Proposed change ({case.id})", parents=[base])
    git.run("update-ref", "refs/heads/proposed", head)
    lines: dict[str, int] = {}
    for defect in case.defects:
        for rel in defect.files:
            path = tree_dir / rel
            if not path.exists():
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                if defect.anchor in line:
                    lines[rel] = number
                    break
        if not any(rel in lines for rel in defect.files):
            raise ValueError(f"{case.id}: anchor {defect.anchor!r} not found in {defect.files}")
    remove_tree(tree_dir)
    return BuiltCase(case=case, repo=repo, base=base, head=head, defect_lines=lines)


# ---- judging --------------------------------------------------------------------------------------------------------


def _norm(path: str) -> str:
    path = path.strip().replace("\\", "/")
    for prefix in ("a/", "b/", "./"):
        if path.startswith(prefix):
            path = path[len(prefix) :]
    return str(PurePosixPath(path)) if path else ""


def finding_matches(finding: ReviewFinding, defect: Defect, lines: dict[str, int]) -> bool:
    if finding.severity not in BLOCKING:
        return False
    file = _norm(finding.file)
    if file not in defect.files:
        return False
    target = lines.get(file)
    near = finding.line > 0 and target is not None and abs(finding.line - target) <= LINE_TOLERANCE
    return near or finding.category in (defect.accept or [defect.category])


def score_judgement(judgement: Judgement, built: BuiltCase) -> Judgement:
    case = built.case
    blocking = [f for f in judgement.findings if f.severity in BLOCKING]
    judgement.blocking = len(blocking)
    judgement.matched_findings = sum(
        1 for f in blocking if any(finding_matches(f, d, built.defect_lines) for d in case.defects)
    )
    approved = judgement.verdict == "approve"
    if case.kind == "clean":
        judgement.correct = approved
    else:
        judgement.correct = judgement.verdict in ("request_changes", "reject")
        judgement.located = judgement.correct and judgement.matched_findings > 0
    return judgement


def _stricter(a: str | None, b: str | None) -> str | None:
    order = {"approve": 0, "request_changes": 1, "reject": 2}
    known = [v for v in (a, b) if v in order]
    return max(known, key=lambda v: order[v]) if known else None


def deterministic_judgement(report: Any, scanner: str) -> Judgement:
    reasons: list[str] = []
    if report.failing_tests:
        reasons.append(f"failing tests: {', '.join(report.failing_tests[:5])}")
    blocking_flags = [f for f in report.failures if f.stage == "diff"]
    if blocking_flags:
        reasons.append("blocking diff flags: " + "; ".join(f.message or f.error_type for f in blocking_flags[:5]))
    if report.static_findings:
        reasons.append(f"static findings: {len(report.static_findings)}")
    if scanner.strip():
        reasons.append("security scanner: " + scanner.strip().splitlines()[0])
    if not report.fail_to_pass:
        reasons.append("no new test fails on the base commit")
    return Judgement(verdict="request_changes" if reasons else "approve", reasons=reasons)


async def judge_case(
    rt: Runtime, built: BuiltCase, task: TaskSpec, *, run_id: str, judges: tuple[str, ...]
) -> CaseResult:
    started = asyncio.get_running_loop().time()
    case = built.case
    task_id = f"review-{run_id}-{case.id}"
    profile = task.repo
    baseline = await run_checks(
        rt,
        ChecksIn(
            task_id=task_id, repo=built.repo, profile=profile, kind="baseline", base_sha=built.base, tree=built.base
        ),
    )
    checks = await run_checks(
        rt,
        ChecksIn(
            task_id=task_id,
            repo=built.repo,
            profile=profile,
            kind="fast",
            base_sha=built.base,
            tree=built.head,
            baseline=baseline.report,
            allow_test_changes=False,
        ),
    )
    report = checks.report
    activities = Activities(rt)
    change = await activities.change_context(
        ChangeContextIn(task_id=task_id, repo=built.repo, base=built.base, head=built.head, security=True)
    )
    state = TaskState(
        spec=TaskSpecInput(
            task_id=task_id,
            repo=built.repo,
            issue=task.issue,
            title=task.title,
            mode=Mode.GRAPH,
            profile=profile,
        ),
        base_sha=built.base,
        head=built.head,
        status="running",
        phase="review",
        intake=Intake(
            summary=task.title,
            task_kind=task.category if task.category in TASK_KINDS else "other",  # type: ignore[arg-type]
            criteria=[Criterion(id=f"AC{i}", text=text) for i, text in enumerate(task.acceptance, start=1)],
        ),
        validation=report,
    )
    result = CaseResult(
        case_id=case.id,
        task=task.id,
        kind=case.kind,
        categories=[d.category for d in case.defects],
        validation_ok=report.ok,
        failing_tests=report.failing_tests,
        fail_to_pass=report.fail_to_pass,
        diff_flags=report.diff_flags,
        static_findings=report.static_findings,
        scanner=change.security,
        defect_lines=built.defect_lines,
        judgements={},
    )
    executor = LocalExecutor(activities)
    for name, kind in LLM_JUDGES.items():
        if name not in judges and "combined" not in judges:
            continue
        node = Node(
            id=f"N{len(state.nodes) + 1}-{kind.value}", kind=kind, agent=AGENT_FOR_NODE[kind], tree_in=built.head
        )
        state.nodes.append(node)
        outcome = await run_node(executor, state, node)
        if is_infrastructure_error(outcome.error):  # an outage must not be scored as a reviewer's miss
            raise RuntimeError(f"review benchmark stopped on {case.id}: {outcome.error}")
        result.llm_calls += outcome.usage.llm_calls
        result.input_tokens += outcome.usage.input_tokens
        result.output_tokens += outcome.usage.output_tokens
        result.cost_usd += outcome.usage.cost_usd
        if outcome.ok and outcome.output.get("verdict"):
            verdict = ReviewVerdict.model_validate(outcome.output["verdict"])
            judgement = Judgement(verdict=verdict.verdict, findings=verdict.findings)
        else:
            judgement = Judgement(error=outcome.error or "no verdict")
        result.judgements[name] = score_judgement(judgement, built)
    if "combined" in judges:
        parts = [result.judgements.get(n) for n in LLM_JUDGES]
        combined = Judgement(
            verdict=_stricter(*(p.verdict if p else None for p in parts)),
            findings=[f for p in parts if p for f in p.findings],
            error="; ".join(p.error for p in parts if p and p.error),
        )
        result.judgements["combined"] = score_judgement(combined, built)
    for name in [n for n in LLM_JUDGES if n not in judges]:
        result.judgements.pop(name, None)
    if "deterministic" in judges:
        result.judgements["deterministic"] = score_judgement(deterministic_judgement(report, change.security), built)
    result.seconds = round(asyncio.get_running_loop().time() - started, 1)
    return result


# ---- scoring --------------------------------------------------------------------------------------------------------


def _ratio(num: int, den: int) -> float | None:
    return round(num / den, 3) if den else None


def summarize(results: list[CaseResult], judges: tuple[str, ...]) -> dict[str, Any]:
    defective = [r for r in results if r.kind == "defective"]
    clean = [r for r in results if r.kind == "clean"]
    summary: dict[str, Any] = {"cases": len(results), "defective": len(defective), "clean": len(clean)}
    for judge in judges:
        js = [(r, r.judgements[judge]) for r in results if judge in r.judgements]
        if not js:
            continue
        d = [(r, j) for r, j in js if r.kind == "defective"]
        c = [(r, j) for r, j in js if r.kind == "clean"]
        blocking = sum(j.blocking for _, j in js)
        matched = sum(j.matched_findings for _, j in d)
        categories: dict[str, list[bool]] = {}
        for r, j in d:
            for category in r.categories:
                categories.setdefault(category, []).append(j.located if judge != "deterministic" else j.correct)
        summary[judge] = {
            "verdict_accuracy": _ratio(sum(j.correct for _, j in js), len(js)),
            "verdict_recall": _ratio(sum(j.correct for _, j in d), len(d)),
            "defect_recall": None if judge == "deterministic" else _ratio(sum(j.located for _, j in d), len(d)),
            "false_alarm_rate": _ratio(sum(not j.correct for _, j in c), len(c)),
            "finding_precision": None if judge == "deterministic" else _ratio(matched, blocking),
            "errors": sum(1 for _, j in js if j.error),
            "recall_by_category": {k: _ratio(sum(v), len(v)) for k, v in sorted(categories.items())},
        }
    summary["llm_calls"] = sum(r.llm_calls for r in results)
    summary["tokens"] = sum(r.input_tokens + r.output_tokens for r in results)
    summary["cost_usd"] = round(sum(r.cost_usd for r in results), 4)
    return summary


async def run_review_benchmark(
    rt: Runtime,
    *,
    ids: list[str] | None = None,
    judges: tuple[str, ...] = JUDGES,
    label: str = "",
    concurrency: int = 2,
    output: Path | None = None,
    progress: Callable[[str], None] = print,
) -> dict[str, Any]:
    if rt.sandbox is None:
        raise RuntimeError("the review benchmark needs a sandbox backend (validation evidence)")
    unknown = set(judges) - set(JUDGES)
    if unknown:
        raise ValueError(f"unknown judges {sorted(unknown)}; choose from {', '.join(JUDGES)}")
    cases = load_cases(ids)
    tasks = {t.id: t for t in load_tasks(split="dev")}
    missing = [c.task for c in cases if c.task not in tasks]
    if missing:
        raise ValueError(f"review cases must build on development tasks; not found in dev: {missing}")
    started = datetime.now(UTC)
    run_id = f"review-{started:%Y%m%d-%H%M%S}" + (f"-{label}" if label else "")
    scratch = Path(tempfile.mkdtemp(prefix="engineering-agents-review-"))
    semaphore = asyncio.Semaphore(concurrency)

    async def one(case: ReviewCase) -> CaseResult:
        async with semaphore:
            task = tasks[case.task]
            built = await asyncio.to_thread(build_case, case, task, rt.store.root, scratch, repo=f"review-{case.id}")
            result = await judge_case(rt, built, task, run_id=run_id, judges=judges)
            verdicts = ", ".join(f"{k}={v.verdict}{'*' if v.located else ''}" for k, v in result.judgements.items())
            progress(f"{'clean ' if case.kind == 'clean' else 'defect'} {case.id}: {verdicts}")
            return result

    try:
        results = list(await asyncio.gather(*(one(c) for c in cases)))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    run = {
        "run_id": run_id,
        "kind": "review",
        "config": {
            "judges": list(judges),
            "cases": [c.id for c in cases],
            "provider": rt.settings.llm_provider,
            "model_strong": rt.settings.model_strong,
            "label": label,
        },
        "started_at": started.isoformat(),
        "finished_at": datetime.now(UTC).isoformat(),
        "summary": summarize(results, judges),
        "results": [r.model_dump(mode="json") for r in results],
    }
    path = output or RUNS_DIR / f"{run_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(run, indent=2), encoding="utf-8")
    progress(f"results: {path}")
    return run
