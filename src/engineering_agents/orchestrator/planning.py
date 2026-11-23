"""Plan validation (the deterministic side of planning) and the fallback plan."""

from __future__ import annotations

import re

from engineering_agents.analysis.diffcheck import PROTECTED
from engineering_agents.analysis.pyindex import is_test_file
from engineering_agents.domain.models import Intake, Plan, RepoMap, Subtask

MAX_IMPLEMENT = 4


def normalise_path(path: str) -> str:
    """The canonical spelling of a repository path (the one the tool policy compares against)."""
    return "/".join(part for part in path.strip().replace("\\", "/").split("/") if part not in ("", "."))


def in_dependency_order(subtasks: list[Subtask]) -> list[Subtask]:
    """The subtasks with every dependency before its dependents (otherwise in plan order). Dependencies on subtasks
    outside the list are ignored; a validated plan has no cycles, and any left are broken by plan order."""
    by_id = {s.id: s for s in subtasks}
    ordered: list[Subtask] = []
    seen: set[str] = set()

    def visit(sub: Subtask) -> None:
        if sub.id in seen:
            return
        seen.add(sub.id)
        for dep in sub.depends_on:
            if dep in by_id:
                visit(by_id[dep])
        ordered.append(sub)

    for sub in subtasks:
        visit(sub)
    return ordered


def normalise_criteria(values: list[str], known: set[str]) -> list[str]:
    """Criterion references reduced to their ids. Found on the development runs: the planner copied whole lines
    ("AC1 (behaviour): The aging_report function accepts ...") instead of "AC1", so every first plan was rejected
    for criteria "not served" and planned again. A reference that starts with a known id is that id; anything else
    is kept as written."""
    if not known:
        return values
    leading = re.compile(r"^\W*(" + "|".join(re.escape(k) for k in sorted(known, key=len, reverse=True)) + r")\b")
    out: list[str] = []
    for value in values:
        match = leading.match(value.strip())
        criterion = match.group(1) if match else value.strip()
        if criterion and criterion not in out:
            out.append(criterion)
    return out


def validate_plan(plan: Plan, intake: Intake | None, repo_files: list[str]) -> tuple[Plan, list[str]]:
    """Return a normalised plan and the problems that make it unusable (empty list: usable)."""
    errors: list[str] = []
    files = set(repo_files)
    subtasks: list[Subtask] = []
    ids: set[str] = set()
    known = {c.id for c in intake.criteria} if intake else set()
    for sub in plan.subtasks:
        sub = sub.model_copy(deep=True)
        sub.files = sorted({normalise_path(f) for f in sub.files if f.strip()})
        sub.new_files_under = sorted({normalise_path(d).rstrip("/") for d in sub.new_files_under if d.strip()})
        sub.criteria = normalise_criteria(sub.criteria, known)
        if sub.id in ids:
            errors.append(f"duplicate subtask id {sub.id}")
        ids.add(sub.id)
        for path in sub.files:
            if any(path == p.rstrip("*").rstrip("/") or path.startswith(p.rstrip("*")) for p in PROTECTED):
                errors.append(f"{sub.id}: {path} is protected")
            elif path not in files and not any(path.startswith(d + "/") for d in sub.new_files_under):
                errors.append(f"{sub.id}: {path} does not exist (list its directory in new_files_under to create it)")
        subtasks.append(sub)
    implement = [s for s in subtasks if s.kind == "implement"]
    tests = [s for s in subtasks if s.kind == "tests"]
    if not implement:
        errors.append("the plan has no implement subtask")
    if len(implement) > MAX_IMPLEMENT:
        errors.append(f"at most {MAX_IMPLEMENT} implement subtasks")
    if not tests:
        subtasks.append(
            Subtask(
                id="T1",
                kind="tests",
                goal="tests for the acceptance criteria",
                criteria=[c.id for c in intake.criteria] if intake else [],
            )
        )
    elif len(tests) > 1:
        errors.append("exactly one tests subtask is expected")
    for sub in subtasks:
        for dep in sub.depends_on:
            if dep not in ids:
                errors.append(f"{sub.id} depends on unknown subtask {dep}")
    if _has_cycle(subtasks):
        errors.append("the subtask dependencies contain a cycle")
    for sub in implement:
        for other in implement:
            if sub.id < other.id and set(sub.files) & set(other.files) and not _ordered(sub, other, subtasks):
                # overlapping scopes cannot run in parallel: run them one after the other
                other.depends_on = sorted({*other.depends_on, sub.id})
    if intake:
        criteria = {c.id for c in intake.criteria}
        covered_impl = set().union(*[set(s.criteria) or criteria for s in implement]) if implement else set()
        missing = criteria - covered_impl
        if missing:
            errors.append(f"criteria not served by any implement subtask: {', '.join(sorted(missing))}")
    return plan.model_copy(update={"subtasks": subtasks}), errors


def _ordered(a: Subtask, b: Subtask, subtasks: list[Subtask]) -> bool:
    by_id = {s.id: s for s in subtasks}

    def reaches(src: Subtask, dst: str, seen: set[str]) -> bool:
        for dep in src.depends_on:
            if dep == dst or (dep not in seen and dep in by_id and reaches(by_id[dep], dst, seen | {dep})):
                return True
        return False

    return reaches(b, a.id, set()) or reaches(a, b.id, set())


def _has_cycle(subtasks: list[Subtask]) -> bool:
    graph = {s.id: list(s.depends_on) for s in subtasks}
    state: dict[str, int] = {}

    def visit(node: str) -> bool:
        if state.get(node) == 1:
            return True
        if state.get(node) == 2:
            return False
        state[node] = 1
        if any(visit(dep) for dep in graph.get(node, []) if dep in graph):
            return True
        state[node] = 2
        return False

    return any(visit(n) for n in graph)


def fallback_plan(intake: Intake | None, repo_map: RepoMap | None, packages: list[str]) -> Plan:
    """One implement subtask over the analysis' best candidates, one tests subtask. Used by the linear mode and when
    the supervisor's plan stays invalid."""
    candidates = [c.path for c in (repo_map.candidates if repo_map else []) if not is_test_file(c.path)][:6]
    criteria = [c.id for c in intake.criteria] if intake else []
    return Plan(
        version=1,
        rationale="fallback plan: one change over the analysis' candidate files",
        subtasks=[
            Subtask(
                id="S1",
                kind="implement",
                goal=intake.summary if intake else "implement the issue",
                files=candidates,
                new_files_under=packages,
                criteria=criteria,
            ),
            Subtask(id="T1", kind="tests", goal="tests for the acceptance criteria", criteria=criteria),
        ],
    )
