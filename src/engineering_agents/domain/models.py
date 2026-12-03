"""Domain model shared by the supervisor, the agents, the engines and the API.

Everything here is plain, serialisable data (Pydantic). The orchestration state is small on purpose: conversations,
tool outputs and test reports live in the transcript and artifact stores and are referenced by id (claim-check).
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic.json_schema import SkipJsonSchema

# ---- task input ------------------------------------------------------------------------------------------------


class Mode(StrEnum):
    GRAPH = "graph"
    LINEAR = "linear"
    SINGLE = "single"
    ORACLE = "oracle"
    NOOP = "noop"
    ENSEMBLE = "ensemble"


class BudgetLimits(BaseModel):
    wall_clock_s: int = 45 * 60
    agent_steps: int = 30
    llm_calls: int = 160
    tokens: int = 2_500_000
    tool_calls: int = 400
    sandbox_runs: int = 60
    repairs: int = 5
    review_rounds: int = 3
    plan_revisions: int = 2


class TaskSpecInput(BaseModel):
    """What a client submits: an issue against a repository at a revision."""

    task_id: str
    repo: str
    base_ref: str = "main"
    issue: str
    title: str = ""
    mode: Mode = Mode.GRAPH
    budgets: BudgetLimits = Field(default_factory=BudgetLimits)
    profile: str = Field(default="", description="sandbox profile; defaults to the repository name")
    labels: list[str] = Field(default_factory=list)
    oracle_patch: str | None = Field(default=None, description="benchmark oracle mode only: the reference patch")
    oracle_outcome: str | None = None
    demo_inject_fault: bool = False
    candidates: int = Field(default=3, ge=1, le=5, description="ensemble mode: engineers working independently")
    sample_temperature: float = Field(
        default=0.7, ge=0.0, le=2.0, description="ensemble mode: sampling temperature of every engineer but the first"
    )


# ---- agent outputs ---------------------------------------------------------------------------------------------


class Criterion(BaseModel):
    id: str = Field(description="AC1, AC2, ...")
    text: str
    kind: Literal["behaviour", "constraint", "test", "non_functional", "refactor"] = "behaviour"
    testable: bool = True


class OpenQuestion(BaseModel):
    question: str
    kind: Literal["alternatives", "deferred", "contradiction", "unspecified"] = Field(
        description="what the issue itself says: alternatives (it names options without choosing one); deferred (it "
        "leaves a value or rule to someone else or to information not given); contradiction (two of its requirements "
        "cannot both hold); unspecified (it does not mention it: the team decides, nobody is asked)"
    )
    issue_quote: str = Field(
        default="",
        description="the exact words of the issue that show it is open: the options, the deferral, the conflict",
    )
    assumption: str = Field(default="", description="what the team does if nobody answers")


class Intake(BaseModel):
    summary: str
    task_kind: Literal[
        "bug_fix",
        "feature",
        "refactor",
        "api_change",
        "database_change",
        "security",
        "performance",
        "dependency_upgrade",
        "other",
    ] = "other"
    criteria: list[Criterion] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    risks: list[
        Literal["dependency_change", "schema_migration", "config_change", "security_sensitive", "public_api_change"]
    ] = Field(default_factory=list)
    # Not in the agent's answer schema: a field to list ambiguities made the intake treat every detail the issue does
    # not mention as a question (intake check, 2026-11-26). Kept for states saved before.
    ambiguities: SkipJsonSchema[list[str]] = Field(default_factory=list)
    # Assumptions come before open questions: under constrained decoding the fields are written in this order.
    assumptions: list[str] = Field(
        default_factory=list,
        description="details the issue does not specify, decided by the team the way the issue and the repository "
        "suggest",
    )
    open_questions: list[OpenQuestion] = Field(
        default_factory=list, description="only decisions the issue itself shows to be open; usually empty"
    )
    needs_clarification: bool = False
    allows_test_changes: bool = Field(default=False, description="the issue asks to change existing tests")
    # The questions put to the requester: set by the orchestrator from the open questions it accepts
    # (orchestrator/clarify.py), so it is not part of the agent's answer schema.
    questions: SkipJsonSchema[list[str]] = Field(default_factory=list)


class FileCandidate(BaseModel):
    path: str
    reason: str = ""
    score: float = 0.0


class RepoMap(BaseModel):
    summary: str = ""
    candidates: list[FileCandidate] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list)
    related_tests: list[str] = Field(default_factory=list)
    conventions: list[str] = Field(default_factory=list)
    package: str = ""


class Subtask(BaseModel):
    id: str
    kind: Literal["implement", "tests"] = "implement"
    goal: str
    files: list[str] = Field(default_factory=list, description="files this subtask may modify")
    new_files_under: list[str] = Field(default_factory=list, description="directories where it may create files")
    criteria: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)


class Plan(BaseModel):
    version: int = 1
    rationale: str = ""
    subtasks: list[Subtask] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)


class ImplementationReport(BaseModel):
    summary: str
    files_changed: list[str] = Field(default_factory=list)
    needs_scope: list[str] = Field(default_factory=list, description="files outside the scope that must change")
    notes: str = ""


class TestReportOut(BaseModel):
    __test__ = False
    summary: str
    test_files: list[str] = Field(default_factory=list)
    criteria_map: dict[str, list[str]] = Field(default_factory=dict, description="criterion id -> test node ids")
    probes: list[dict[str, Any]] = Field(default_factory=list)


class ReviewFinding(BaseModel):
    severity: Literal["blocker", "major", "minor", "nit"] = "major"
    file: str = ""
    line: int = 0
    category: Literal["logic", "scope", "missing_criterion", "tests", "security", "style", "other"] = "logic"
    message: str
    route_to: Literal["implementation", "tests", "plan"] = "implementation"


class ReviewVerdict(BaseModel):
    verdict: Literal["approve", "request_changes", "reject"]
    summary: str = ""
    findings: list[ReviewFinding] = Field(default_factory=list)
    criteria_met: dict[str, bool] = Field(default_factory=dict)


class FailureClass(StrEnum):
    CODE = "code_defect"
    TEST = "test_defect"
    ENVIRONMENT = "environment"
    SPEC = "spec_conflict"
    PREEXISTING = "preexisting"
    FLAKY = "flaky"
    TIMEOUT = "timeout"
    STATIC = "static"
    TAMPERING = "test_tampering"
    WEAK_TESTS = "weak_tests"


class Failure(BaseModel):
    fingerprint: str
    stage: str
    nodeid: str = ""
    file: str = ""
    line: int = 0
    error_type: str = ""
    message: str = ""
    excerpt: str = ""
    classification: FailureClass | None = None
    reason: str = ""


# ---- orchestration ---------------------------------------------------------------------------------------------


class NodeKind(StrEnum):
    INTAKE = "intake"
    BASELINE = "baseline"
    ANALYZE = "analyze"
    PLAN = "plan"
    IMPLEMENT = "implement"
    WRITE_TESTS = "write_tests"
    MERGE = "merge"
    VALIDATE = "validate"
    ANALYZE_FAILURE = "analyze_failure"
    REVIEW = "review"
    SECURITY_REVIEW = "security_review"
    FULL_VALIDATION = "full_validation"
    DELIVER = "deliver"
    SINGLE_AGENT = "single_agent"
    ORACLE = "oracle"
    SET_ASIDE_TESTS = "set_aside_tests"
    ENGINEER = "engineer"
    CROSS_CHECK = "cross_check"


class NodeStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


AGENT_FOR_NODE: dict[NodeKind, str] = {
    NodeKind.INTAKE: "intake",
    NodeKind.BASELINE: "ci",
    NodeKind.ANALYZE: "repo_analysis",
    NodeKind.PLAN: "supervisor",
    NodeKind.IMPLEMENT: "implementation",
    NodeKind.WRITE_TESTS: "test_engineer",
    NodeKind.MERGE: "ci",
    NodeKind.VALIDATE: "static_quality",
    NodeKind.ANALYZE_FAILURE: "failure_analysis",
    NodeKind.REVIEW: "reviewer",
    NodeKind.SECURITY_REVIEW: "security",
    NodeKind.FULL_VALIDATION: "ci",
    NodeKind.DELIVER: "delivery",
    NodeKind.SINGLE_AGENT: "engineer",
    NodeKind.ORACLE: "oracle",
    NodeKind.SET_ASIDE_TESTS: "ci",
    NodeKind.ENGINEER: "candidate",
    NodeKind.CROSS_CHECK: "ci",
}


class Node(BaseModel):
    id: str
    kind: NodeKind
    agent: str
    status: NodeStatus = NodeStatus.PENDING
    depends_on: list[str] = Field(default_factory=list)
    subtask_id: str | None = None
    lane: str = "main"
    instructions: str = ""
    target: str = Field(default="", description="the tree this node starts from or checks, when not the head")
    attempt: int = 1
    tree_in: str = ""
    tree_out: str = ""
    summary: str = ""
    error: str = ""
    started_at: datetime | None = None
    finished_at: datetime | None = None
    llm_calls: int = 0
    tool_calls: int = 0


class Usage(BaseModel):
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    tool_calls: int = 0
    policy_denials: int = 0
    sandbox_runs: int = 0
    sandbox_seconds: float = 0.0
    repairs: int = 0
    review_rounds: int = 0
    plan_revisions: int = 0

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def add(self, other: Usage) -> Usage:
        data = self.model_dump()
        for key, value in other.model_dump().items():
            data[key] = data[key] + value
        return Usage.model_validate(data)


class Approval(BaseModel):
    id: str
    kind: Literal["dependency_change", "schema_migration", "config_change"]
    subject: str
    details: str = ""
    status: Literal["pending", "approved", "rejected", "expired"] = "pending"
    decided_by: str = ""
    reason: str = ""
    requested_at: datetime | None = None
    decided_at: datetime | None = None
    digest: str = Field(default="", description="hash of the content this approval covers")


class Outcome(StrEnum):
    DELIVERED = "delivered"
    NEEDS_CLARIFICATION = "needs_clarification"
    ESCALATED = "escalated"
    REJECTED = "rejected"
    FAILED = "failed"
    CANCELLED = "cancelled"


class StageResult(BaseModel):
    name: str
    ok: bool
    summary: str = ""
    artifact: str = ""
    duration_s: float = 0.0


class ValidationReport(BaseModel):
    tree: str
    kind: Literal["baseline", "fast", "full"]
    ok: bool
    stages: list[StageResult] = Field(default_factory=list)
    failures: list[Failure] = Field(default_factory=list)
    failing_tests: list[str] = Field(default_factory=list)
    passed_tests: int = 0
    new_tests: list[str] = Field(default_factory=list)
    fail_to_pass: list[str] = Field(default_factory=list)
    static_findings: list[str] = Field(default_factory=list)
    static_errors: list[str] = Field(default_factory=list, description="static checkers that crashed on this tree")
    approvals_needed: list[str] = Field(default_factory=list)
    approval_digests: dict[str, str] = Field(default_factory=dict, description="approval kind -> hash of its files")
    diff_flags: list[str] = Field(default_factory=list)
    changed_files: list[str] = Field(default_factory=list)
    sandbox_runs: int = 0
    sandbox_seconds: float = 0.0


class Candidate(BaseModel):
    """Ensemble mode: one engineer's independent change, its validation and how it does on the independent tests."""

    lane: str
    temperature: float | None = Field(default=None, description="None: the configured default")
    tree: str = ""
    nodes: list[str] = Field(default_factory=list, description="the engineer nodes that worked on it")
    validation: ValidationReport | None = None
    repairs: int = 0
    blind_passed: list[str] = Field(default_factory=list)
    blind_failed: list[str] = Field(default_factory=list)
    blind_messages: dict[str, str] = Field(default_factory=dict, description="failing independent test -> message")
    checked_tree: str = Field(default="", description="the tree the independent tests were last run on")
    note: str = ""


class Delivery(BaseModel):
    branch: str
    commit: str
    pr_title: str
    pr_body_artifact: str
    files_changed: list[str] = Field(default_factory=list)
    insertions: int = 0
    deletions: int = 0
    pr_url: str = ""


class TaskState(BaseModel):
    """The orchestration state of one task — everything the supervisor decides on."""

    spec: TaskSpecInput
    base_sha: str = ""
    head: str = Field(default="", description="current integration checkpoint (commit sha)")
    lanes: dict[str, str] = Field(default_factory=dict, description="lane -> checkpoint for parallel subtasks")
    status: str = "created"
    nodes: list[Node] = Field(default_factory=list)
    intake: Intake | None = None
    clarification_answers: list[str] = Field(default_factory=list)
    clarification_requested: bool = False
    repo_map: RepoMap | None = None
    plan: Plan | None = None
    tests_report: TestReportOut | None = None
    baseline: ValidationReport | None = None
    validation: ValidationReport | None = None
    full_validation: ValidationReport | None = None
    failures: list[Failure] = Field(default_factory=list)
    failure_history: dict[str, int] = Field(default_factory=dict, description="fingerprint -> times seen")
    test_failures: dict[str, int] = Field(
        default_factory=dict, description="test function -> failed validations it failed in"
    )
    set_aside_tests: list[str] = Field(
        default_factory=list, description="the team's own tests taken out of the change (orchestrator/supervisor.py)"
    )
    set_aside_failed: list[str] = Field(
        default_factory=list, description="disputed tests that could not be found in the change (not tried again)"
    )
    review: ReviewVerdict | None = None
    security: ReviewVerdict | None = None
    approvals: list[Approval] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    delivery: Delivery | None = None
    outcome: Outcome | None = None
    outcome_reason: str = ""
    started_at: datetime | None = None
    finished_at: datetime | None = None
    next_node: int = 1
    event_seq: int = 0
    cancel_requested: bool = False
    phase: str = "start"
    repo_files: list[str] = Field(default_factory=list)
    packages: list[str] = Field(default_factory=list)
    round_start_head: str = ""
    round_nodes: list[str] = Field(default_factory=list, description="build nodes since the last merge")
    fault_injected: bool = False
    triage_done_for: str = Field(default="", description="tree whose failures were already triaged by the LLM")
    clarification_round: int = 0
    plan_errors: list[str] = Field(default_factory=list)
    merge_conflicts: list[str] = Field(default_factory=list)
    intake_attempts: int = 0
    plan_attempts: int = 0
    candidates: list[Candidate] = Field(default_factory=list, description="ensemble mode")
    blind_tree: str = Field(default="", description="ensemble mode: the independent tests on top of the base")
    blind_informative: list[str] = Field(
        default_factory=list, description="independent tests that fail on the base commit"
    )
    blind_suspect: list[str] = Field(
        default_factory=list, description="informative independent tests that no valid candidate passes"
    )
    chosen: str = Field(default="", description="ensemble mode: the lane of the candidate being delivered")
    rejected_candidates: list[str] = Field(default_factory=list, description="lanes the reviewer rejected")
    head_fix: str = Field(default="", description="ensemble mode: why the chosen change is being repaired")
    head_fixes: int = 0
    fallback_tree: str = Field(default="", description="the last validated tree of the chosen candidate")
    fallback_validation: ValidationReport | None = None
    blind_repair_done: bool = False
    intake_rechecked: bool = Field(default=False, description="the intake was asked to look at undecided words again")
    review_declined: bool = Field(
        default=False, description="ensemble: the engineer changed nothing for the reviewers' findings"
    )
    engineer_reply: str = Field(default="", description="ensemble: the engineer's answer to the reviewers' findings")
    disputed_findings: list[str] = Field(
        default_factory=list, description="ensemble: review findings the engineer declined, delivered as disputed"
    )

    def node(self, node_id: str) -> Node:
        for node in self.nodes:
            if node.id == node_id:
                return node
        raise KeyError(node_id)

    def nodes_of(self, kind: NodeKind) -> list[Node]:
        return [n for n in self.nodes if n.kind == kind]

    def last(self, kind: NodeKind) -> Node | None:
        nodes = self.nodes_of(kind)
        return nodes[-1] if nodes else None

    def candidate(self, lane: str) -> Candidate | None:
        return next((c for c in self.candidates if c.lane == lane), None)

    def open_nodes(self) -> list[Node]:
        return [n for n in self.nodes if n.status in (NodeStatus.PENDING, NodeStatus.RUNNING)]


class NodeResult(BaseModel):
    """What running one node produced; applied to the state by the supervisor's reducer."""

    node_id: str
    ok: bool
    summary: str = ""
    error: str = ""
    tree_out: str = ""
    output: dict[str, Any] = Field(default_factory=dict)
    usage: Usage = Field(default_factory=Usage)
    started_at: datetime | None = None
    finished_at: datetime | None = None
