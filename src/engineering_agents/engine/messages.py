"""Inputs and outputs of the deterministic activities (everything that is not an LLM step or a tool call)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from engineering_agents.domain.models import Delivery, ValidationReport


class RepoContextIn(BaseModel):
    task_id: str
    repo: str
    tree: str
    issue: str


class RepoContextOut(BaseModel):
    overview: str
    ranking: str
    ranked: list[dict[str, Any]] = Field(default_factory=list)
    repo_files: list[str] = Field(default_factory=list)
    packages: list[str] = Field(default_factory=list)
    related_tests: list[str] = Field(default_factory=list)


class ChangeContextIn(BaseModel):
    task_id: str
    repo: str
    base: str
    head: str
    security: bool = False


class ChangeContextOut(BaseModel):
    diff: str
    changed_files: list[str] = Field(default_factory=list)
    security: str = ""


class ChecksIn(BaseModel):
    task_id: str
    repo: str
    profile: str
    kind: str  # baseline | fast | full
    base_sha: str
    tree: str
    baseline: ValidationReport | None = None
    scope_files: list[str] = Field(default_factory=list)
    scope_dirs: list[str] = Field(default_factory=list)
    allow_test_changes: bool = False
    require_change: bool = True
    require_fail_to_pass: bool = True
    probes: list[dict[str, Any]] = Field(default_factory=list)


class ChecksOut(BaseModel):
    ran: bool
    error: str = ""
    report: ValidationReport


class MergeIn(BaseModel):
    task_id: str
    repo: str
    base: str
    lanes: list[tuple[str, str]]


class MergeOut(BaseModel):
    ok: bool
    head: str
    conflicts: list[str] = Field(default_factory=list)


class DeliverIn(BaseModel):
    task_id: str
    repo: str
    base_sha: str
    head: str
    title: str
    body: str


class DeliverOut(BaseModel):
    delivery: Delivery


class OracleIn(BaseModel):
    task_id: str
    repo: str
    base_sha: str
    patch: str


class SetAsideIn(BaseModel):
    task_id: str
    repo: str
    base_sha: str
    tree: str
    tests: list[str]


class TreeOut(BaseModel):
    tree: str
    detail: str = ""


class FaultIn(BaseModel):
    task_id: str
    repo: str
    base: str
    tree: str


class EventsIn(BaseModel):
    task_id: str
    events: list[dict[str, Any]]
    state: dict[str, Any] | None = None


class CleanupIn(BaseModel):
    task_id: str
    repo: str
