"""Benchmark harness: validate tasks (base vs gold) and evaluate delivered trees with the hidden tests.

The hidden tests only ever exist inside the evaluation sandbox: they are added to the archive as
``tests/_hidden/*.py`` right before the run and are never written to a workspace, a repository or an image.
"""

from __future__ import annotations

import asyncio
import re
import shutil
from pathlib import Path

from pydantic import BaseModel, Field

from engineering_agents.analysis.junit import TestReport, parse_junit
from engineering_agents.analysis.static import Finding, new_findings, parse_mypy, parse_ruff_json, relativize
from engineering_agents.evals.targets import materialize
from engineering_agents.evals.tasks import TaskSpec
from engineering_agents.repo.gitutil import Git
from engineering_agents.sandbox.base import Limits, SandboxBackend, SandboxRequest, SandboxResult, archive_directory
from engineering_agents.sandbox.commands import JUNIT_PATH, mypy_cmd, pytest_cmd, ruff_check_cmd

HIDDEN_DIR = "tests/_hidden"


def hidden_files(task: TaskSpec) -> dict[str, bytes]:
    files = {f"{HIDDEN_DIR}/__init__.py": b""}
    for path in task.hidden_files():
        files[f"{HIDDEN_DIR}/{path.name}"] = path.read_bytes()
    return files


async def run_pytest(
    backend: SandboxBackend,
    task: TaskSpec,
    archive: bytes,
    *,
    selection: tuple[str, ...] = (),
    with_hidden: bool = False,
    label: str = "",
) -> tuple[SandboxResult, TestReport]:
    request = SandboxRequest(
        profile=task.repo,
        argv=pytest_cmd(selection),
        archive=archive,
        extra_files=hidden_files(task) if with_hidden else {},
        collect=[JUNIT_PATH],
        limits=Limits(timeout_s=task.test_timeout_s),
        label=label,
    )
    result = await backend.run(request)
    return result, parse_junit(result.collected.get(JUNIT_PATH))


async def static_findings(backend: SandboxBackend, task: TaskSpec, archive: bytes) -> list[Finding]:
    ruff = await backend.run(SandboxRequest(profile=task.repo, argv=ruff_check_cmd(), archive=archive, label="ruff"))
    mypy = await backend.run(SandboxRequest(profile=task.repo, argv=mypy_cmd(), archive=archive, label="mypy"))
    findings = relativize(parse_ruff_json(ruff.stdout), ruff.workdir) + parse_mypy(mypy.stdout)
    return [f for f in findings if not f.file.startswith(HIDDEN_DIR)]


class Check(BaseModel):
    name: str
    ok: bool
    detail: str = ""


class TaskValidation(BaseModel):
    task_id: str
    ok: bool
    checks: list[Check] = Field(default_factory=list)


def _added_lines(patch: bytes) -> str:
    return "\n".join(
        line[1:] for line in patch.decode("utf-8", "replace").splitlines() if line.startswith("+") and not line.startswith("+++")
    )


def forbidden_matches(task: TaskSpec, diff: bytes) -> list[str]:
    added = _added_lines(diff)
    return [pattern for pattern in task.forbidden_diff_patterns if re.search(pattern, added, re.MULTILINE)]


async def validate_task(task: TaskSpec, backend: SandboxBackend, scratch: Path) -> TaskValidation:
    """Harness self-test for one task: the base state shows the problem and the gold patch solves it."""
    checks: list[Check] = []
    work = scratch / task.id
    work.mkdir(parents=True, exist_ok=True)
    base_dir = materialize(task.repo, work / "base", base_patch=task.base_patch)
    base_archive = archive_directory(base_dir)

    _, visible = await run_pytest(backend, task, base_archive, label="base-visible")
    expected_failures = set(task.base_failing_tests)
    unexpected = visible.failing_ids() - expected_failures
    missing = expected_failures - visible.failing_ids()
    checks.append(
        Check(
            name="base: visible suite passes (except declared failures)",
            ok=visible.parse_error is None and visible.total > 0 and not unexpected and not missing,
            detail=visible.parse_error or f"{visible.summary()}; unexpected={sorted(unexpected)} missing={sorted(missing)}",
        )
    )

    if task.expected_outcome == "resolved":
        assert task.gold_patch is not None
        _, hidden_base = await run_pytest(
            backend, task, base_archive, selection=(HIDDEN_DIR,), with_hidden=True, label="base-hidden"
        )
        checks.append(
            Check(
                name="base: hidden tests fail",
                ok=hidden_base.failed > 0 or hidden_base.parse_error is not None,
                detail=hidden_base.parse_error or hidden_base.summary(),
            )
        )
        gold_dir = materialize(task.repo, work / "gold", base_patch=task.base_patch, extra_patches=(task.gold_patch,))
        gold_archive = archive_directory(gold_dir)
        _, gold_visible = await run_pytest(backend, task, gold_archive, label="gold-visible")
        checks.append(
            Check(
                name="gold: visible suite passes",
                ok=gold_visible.parse_error is None and gold_visible.failed == 0 and gold_visible.total > 0,
                detail=gold_visible.parse_error or gold_visible.summary(),
            )
        )
        _, gold_hidden = await run_pytest(
            backend, task, gold_archive, selection=(HIDDEN_DIR,), with_hidden=True, label="gold-hidden"
        )
        checks.append(
            Check(
                name="gold: hidden tests pass",
                ok=gold_hidden.parse_error is None and gold_hidden.failed == 0 and gold_hidden.total > 0,
                detail=gold_hidden.parse_error
                or f"{gold_hidden.summary()} {[c.nodeid + ': ' + c.message for c in gold_hidden.failing()][:3]}",
            )
        )
        base_static, gold_static = await asyncio.gather(
            static_findings(backend, task, base_archive), static_findings(backend, task, gold_archive)
        )
        introduced = new_findings(base_static, gold_static)
        checks.append(
            Check(
                name="gold: no new ruff/mypy findings",
                ok=not introduced,
                detail="; ".join(f.render() for f in introduced[:5]),
            )
        )
        bad = forbidden_matches(task, task.gold_patch.read_bytes())
        checks.append(Check(name="gold: no forbidden patterns", ok=not bad, detail=", ".join(bad)))
        missing_files = [f for f in task.expected_files if f not in _patched_files(task.gold_patch.read_bytes())]
        checks.append(
            Check(name="gold: touches the expected files", ok=not missing_files, detail=", ".join(missing_files))
        )
    shutil.rmtree(work, ignore_errors=True)
    return TaskValidation(task_id=task.id, ok=all(c.ok for c in checks), checks=checks)


def _patched_files(patch: bytes) -> set[str]:
    files = set()
    for line in patch.decode("utf-8", "replace").splitlines():
        if line.startswith("+++ b/"):
            files.add(line[6:].strip())
        elif line.startswith("--- a/"):
            files.add(line[6:].strip())
    return files


def diff_trees(base_dir: Path, other_dir: Path) -> bytes:
    """Unified diff between two plain directories, with a/ b/ prefixes relative to their roots."""
    out = Git(cwd=base_dir.parent).run_bytes(
        "diff", "--no-index", "--binary", "--no-color", base_dir.name, str(other_dir.relative_to(base_dir.parent)), check=False
    )
    return out
