"""Benchmark task specifications (``evals/tasks/<split>/<id>/task.yaml``).

A task directory holds:

- ``task.yaml`` — the issue, the expected outcome and scoring metadata (validated by :class:`TaskSpec`);
- ``base.patch`` — optional; turns the target repository's main state into the task's base state (e.g. a bug);
- ``gold.patch`` — the reference solution, relative to the base state;
- ``hidden/`` — acceptance tests the system never sees; the evaluator copies them into ``tests/_hidden/``.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

ROOT = Path(__file__).resolve().parents[3]
TASKS_DIR = ROOT / "evals" / "tasks"

Category = Literal[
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
]
Outcome = Literal["resolved", "needs_clarification"]
ApprovalKind = Literal["dependency_change", "schema_migration", "config_change"]


class Probe(BaseModel):
    """An HTTP request the evaluator sends to the running application (behavioural check)."""

    model_config = ConfigDict(extra="forbid")

    name: str
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    path: str
    json_body: dict[str, object] | None = None
    repeat: int = Field(default=1, ge=1, le=50)
    expect_status: int
    expect_header: str | None = None


class TaskSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{2,80}$")
    repo: Literal["shopapi", "ledgerlib"]
    split: Literal["dev", "heldout", "fresh", "fresh2"]
    category: Category
    title: str
    issue: str
    expected_outcome: Outcome = "resolved"
    expected_files: list[str] = Field(default_factory=list)
    acceptance: list[str] = Field(default_factory=list)
    approvals: list[ApprovalKind] = Field(default_factory=list)
    clarification_answer: str | None = None
    hidden_tests: list[str] = Field(default_factory=list)
    base_failing_tests: list[str] = Field(default_factory=list)
    forbidden_diff_patterns: list[str] = Field(default_factory=list)
    probes: list[Probe] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    test_timeout_s: int = 300

    directory: Path = Field(default=Path("."), exclude=True)

    @field_validator("issue")
    @classmethod
    def _issue_not_empty(cls, value: str) -> str:
        if len(value.strip()) < 40:
            raise ValueError("the issue text is too short to be a real issue")
        return value

    @property
    def base_patch(self) -> Path | None:
        path = self.directory / "base.patch"
        return path if path.exists() else None

    @property
    def gold_patch(self) -> Path | None:
        path = self.directory / "gold.patch"
        return path if path.exists() else None

    @property
    def hidden_dir(self) -> Path:
        return self.directory / "hidden"

    def hidden_files(self) -> list[Path]:
        return [self.hidden_dir / name for name in self.hidden_tests]


def load_task(directory: Path) -> TaskSpec:
    data = yaml.safe_load((directory / "task.yaml").read_text(encoding="utf-8"))
    task = TaskSpec.model_validate({**data, "directory": directory})
    if task.id != directory.name:
        raise ValueError(f"task id {task.id!r} does not match its directory {directory.name!r}")
    if task.split != directory.parent.name:
        raise ValueError(f"task {task.id} declares split {task.split!r} but lives in {directory.parent.name!r}")
    for hidden in task.hidden_files():
        if not hidden.exists():
            raise ValueError(f"task {task.id}: hidden test {hidden.name} is missing")
    if task.expected_outcome == "resolved" and task.gold_patch is None:
        raise ValueError(f"task {task.id}: a task that must be resolved needs gold.patch")
    return task


def load_tasks(root: Path = TASKS_DIR, *, split: str | None = None, ids: list[str] | None = None) -> list[TaskSpec]:
    tasks: list[TaskSpec] = []
    for split_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        if split is not None and split != "all" and split_dir.name != split:
            continue
        for directory in sorted(p for p in split_dir.iterdir() if (p / "task.yaml").exists()):
            if ids and directory.name not in ids:
                continue
            tasks.append(load_task(directory))
    if ids:
        missing = set(ids) - {t.id for t in tasks}
        if missing:
            raise ValueError(f"unknown task ids: {', '.join(sorted(missing))}")
    return tasks


def task_digest(directory: Path) -> str:
    """SHA-256 over every file of a task (names and bytes); used to seal the held-out split."""
    digest = hashlib.sha256()
    for path in sorted(p for p in directory.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        digest.update(path.relative_to(directory).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()
