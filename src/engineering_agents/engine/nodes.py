"""Run one node of the task graph: gather its context, run its agent or its deterministic activity, return a result.

Deterministic orchestration code (no I/O of its own): it runs inside the Temporal workflow as well as in the local
engine.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from engineering_agents.agents.loop import AgentOutcome, AgentRun, run_agent
from engineering_agents.agents.prompts import build_prompt, subtask_of
from engineering_agents.analysis.pyindex import is_test_file
from engineering_agents.domain.models import (
    FileCandidate,
    Mode,
    Node,
    NodeKind,
    NodeResult,
    RepoMap,
    TaskState,
    Usage,
)
from engineering_agents.engine.messages import (
    ChangeContextIn,
    ChangeContextOut,
    ChecksIn,
    ChecksOut,
    CrossCheckIn,
    CrossCheckOut,
    DeliverIn,
    DeliverOut,
    FaultIn,
    MergeIn,
    MergeOut,
    OracleIn,
    RepoContextIn,
    RepoContextOut,
    SetAsideIn,
    TreeOut,
)
from engineering_agents.engine.protocol import Executor, ScopeModel
from engineering_agents.orchestrator.report import pr_body, pr_title


def _profile(state: TaskState) -> str:
    return state.spec.profile or state.spec.repo


def _agent_run(
    state: TaskState,
    node: Node,
    prompt: str,
    scope: ScopeModel | None = None,
    temperature: float | None = None,
    require_change: bool = False,
) -> AgentRun:
    limits = state.spec.budgets
    return AgentRun(
        temperature=temperature,
        require_change=require_change,
        max_llm_calls=max(1, limits.llm_calls - state.usage.llm_calls),
        deadline=state.started_at + timedelta(seconds=limits.wall_clock_s) if state.started_at else None,
        task_id=state.spec.task_id,
        node_id=node.id,
        agent=node.agent,
        prompt=prompt,
        repo=state.spec.repo,
        profile=_profile(state),
        base_sha=state.base_sha,
        tree=node.tree_in or state.head,
        lane=node.lane,
        scope=scope or ScopeModel(),
        max_steps=None,
    )


def _result(node: Node, outcome: AgentOutcome, output: dict[str, Any], summary: str = "") -> NodeResult:
    return NodeResult(
        node_id=node.id,
        ok=outcome.ok,
        summary=summary or str(outcome.output.get("summary", ""))[:500],
        error=outcome.error,
        tree_out=outcome.tree,
        output=output,
        usage=outcome.usage.model_copy(),
    )


def implementation_scope(state: TaskState, node: Node) -> ScopeModel:
    sub = subtask_of(state, node.subtask_id)
    if sub is not None:
        return ScopeModel(files=sub.files, dirs=sub.new_files_under)
    # a repair: everything the plan allowed, plus the source files the failures point at
    files: set[str] = set()
    dirs: set[str] = set(state.packages)
    for s in state.plan.subtasks if state.plan else []:
        if s.kind == "implement":
            files.update(s.files)
            dirs.update(s.new_files_under)
    for failure in state.validation.failures if state.validation else []:
        if failure.file and not is_test_file(failure.file) and failure.file in state.repo_files:
            files.add(failure.file)
    for finding in state.review.findings if state.review else []:
        if finding.file and not is_test_file(finding.file) and finding.file in state.repo_files:
            files.add(finding.file)
    if state.validation is not None:
        files.update(p for p in state.validation.changed_files if not is_test_file(p))
    return ScopeModel(files=sorted(files), dirs=sorted(dirs))


async def run_node(ex: Executor, state: TaskState, node: Node) -> NodeResult:
    started = ex.now()
    try:
        result = await _run(ex, state, node)
    except Exception as exc:  # noqa: BLE001 - a failed activity fails the node; the supervisor decides what next
        result = NodeResult(node_id=node.id, ok=False, error=f"{type(exc).__name__}: {exc}"[:2000])
    result.started_at = started
    result.finished_at = ex.now()
    return result


async def _run(ex: Executor, state: TaskState, node: Node) -> NodeResult:
    spec = state.spec
    kind = node.kind
    task_id = spec.task_id
    if kind in (NodeKind.BASELINE, NodeKind.VALIDATE, NodeKind.FULL_VALIDATION):
        scope = implementation_scope(state, node) if state.plan else ScopeModel()
        checks = await ex.call(
            "run_checks",
            ChecksIn(
                task_id=task_id,
                repo=spec.repo,
                profile=_profile(state),
                kind={NodeKind.BASELINE: "baseline", NodeKind.VALIDATE: "fast"}.get(kind, "full"),
                base_sha=state.base_sha,
                tree=state.base_sha if kind == NodeKind.BASELINE else (node.target or state.head),
                baseline=state.baseline,
                scope_files=scope.files,
                scope_dirs=scope.dirs,
                allow_test_changes=bool(state.intake and state.intake.allows_test_changes),
                require_change=spec.mode != Mode.NOOP,
                require_fail_to_pass=bool(state.intake is None or state.intake.task_kind not in ("refactor",))
                and spec.mode in (Mode.GRAPH, Mode.LINEAR, Mode.ENSEMBLE),
                probes=state.tests_report.probes if state.tests_report else [],
            ),
            ChecksOut,
        )
        usage = Usage(sandbox_runs=checks.report.sandbox_runs, sandbox_seconds=checks.report.sandbox_seconds)
        return NodeResult(
            node_id=node.id,
            ok=checks.ran,
            error=checks.error,
            output={"report": checks.report.model_dump(mode="json")},
            summary=f"{checks.report.kind}: {'ok' if checks.report.ok else 'failing'}",
            usage=usage,
            tree_out=checks.report.tree,
        )
    if kind == NodeKind.MERGE:
        lanes = [
            (state.node(n).lane, state.node(n).tree_out)
            for n in state.round_nodes
            if state.node(n).tree_out and state.node(n).status.value == "succeeded"
        ]
        merged = await ex.call(
            "merge_lanes", MergeIn(task_id=task_id, repo=spec.repo, base=state.round_start_head, lanes=lanes), MergeOut
        )
        return NodeResult(
            node_id=node.id,
            ok=merged.ok,
            tree_out=merged.head,
            output={"conflicts": merged.conflicts, "partial_head": merged.head},
            error="merge conflict: " + ", ".join(merged.conflicts) if merged.conflicts else "",
            summary=f"merged {len(lanes)} lane(s)",
        )
    if kind == NodeKind.DELIVER:
        delivered = await ex.call(
            "deliver",
            DeliverIn(
                task_id=task_id,
                repo=spec.repo,
                base_sha=state.base_sha,
                head=state.head,
                title=pr_title(state),
                body=pr_body(state),
            ),
            DeliverOut,
        )
        return NodeResult(
            node_id=node.id,
            ok=True,
            output={"delivery": delivered.delivery.model_dump(mode="json")},
            summary=f"branch {delivered.delivery.branch}",
            tree_out=delivered.delivery.commit,
        )
    if kind == NodeKind.ORACLE:
        applied = await ex.call(
            "oracle_apply",
            OracleIn(task_id=task_id, repo=spec.repo, base_sha=state.base_sha, patch=spec.oracle_patch or ""),
            TreeOut,
        )
        return NodeResult(node_id=node.id, ok=True, tree_out=applied.tree, summary="reference patch applied")
    if kind == NodeKind.CROSS_CHECK:
        trees = {c.lane: c.tree for c in state.candidates if c.tree and c.validation and c.validation.ok}
        trees = {lane: tree for lane, tree in trees.items() if lane not in state.rejected_candidates}
        crossed = await ex.call(
            "cross_check",
            CrossCheckIn(
                task_id=task_id,
                repo=spec.repo,
                profile=_profile(state),
                base_sha=state.base_sha,
                tests_tree=state.blind_tree,
                candidates=trees,
            ),
            CrossCheckOut,
        )
        return NodeResult(
            node_id=node.id,
            ok=True,
            output=crossed.model_dump(mode="json"),
            summary=f"{len(crossed.informative)} of {len(crossed.tests)} independent tests fail on the base",
            usage=Usage(sandbox_runs=crossed.sandbox_runs, sandbox_seconds=crossed.sandbox_seconds),
            tree_out=state.head,
        )
    if kind == NodeKind.SET_ASIDE_TESTS:  # the test ids are the node's instructions, one per line
        tests = [line for line in node.instructions.splitlines() if line.strip()]
        out = await ex.call(
            "set_aside_tests",
            SetAsideIn(task_id=task_id, repo=spec.repo, base_sha=state.base_sha, tree=state.head, tests=tests),
            TreeOut,
        )
        removed = [line for line in out.detail.splitlines() if line]
        return NodeResult(
            node_id=node.id,
            ok=bool(removed),
            tree_out=out.tree,
            output={"set_aside": removed},
            summary=f"set aside: {', '.join(removed)}" if removed else "",
            error="" if removed else "the test could not be found in the change",
        )

    # ---- agent nodes ----
    context: dict[str, Any] = {}
    if kind in (NodeKind.INTAKE, NodeKind.ANALYZE, NodeKind.SINGLE_AGENT) or (
        kind == NodeKind.ENGINEER and not node.instructions
    ):
        repo_ctx = await ex.call(
            "repo_context",
            RepoContextIn(task_id=task_id, repo=spec.repo, tree=state.base_sha, issue=spec.issue),
            RepoContextOut,
        )
        context = repo_ctx.model_dump()
    if kind in (NodeKind.REVIEW, NodeKind.SECURITY_REVIEW, NodeKind.ANALYZE_FAILURE) or (
        kind == NodeKind.ENGINEER and node.instructions
    ):
        change = await ex.call(
            "change_context",
            ChangeContextIn(
                task_id=task_id,
                repo=spec.repo,
                base=state.base_sha,
                head=node.target if kind == NodeKind.ENGINEER else state.head,
                security=kind == NodeKind.SECURITY_REVIEW,
            ),
            ChangeContextOut,
        )
        context = change.model_dump()
    prompt = build_prompt(state, kind, node.id, context)

    if kind == NodeKind.INTAKE:
        outcome = await run_agent(ex, _agent_run(state, node, prompt))
        return _result(node, outcome, {"intake": outcome.output} if outcome.ok else {})
    if kind == NodeKind.ANALYZE:
        outcome = await run_agent(ex, _agent_run(state, node, prompt))
        ranked = context.get("ranked", [])
        if outcome.ok:
            repo_map = RepoMap.model_validate(outcome.output)
        else:  # the deterministic ranking is a usable map on its own
            repo_map = RepoMap(
                summary="deterministic ranking (analysis agent failed)",
                candidates=[FileCandidate(path=r["path"], reason=r["reason"], score=r["score"]) for r in ranked],
                related_tests=context.get("related_tests", []),
            )
        repo_map.package = repo_map.package or ",".join(context.get("packages", []))
        result = _result(
            node,
            outcome,
            {
                "repo_map": repo_map.model_dump(mode="json"),
                "repo_files": context.get("repo_files", []),
                "packages": context.get("packages", []),
            },
        )
        result.ok = True
        result.tree_out = state.base_sha
        return result
    if kind == NodeKind.PLAN:
        outcome = await run_agent(ex, _agent_run(state, node, prompt))
        return _result(node, outcome, {"plan": outcome.output} if outcome.ok else {})
    if kind == NodeKind.IMPLEMENT:
        outcome = await run_agent(ex, _agent_run(state, node, prompt, implementation_scope(state, node)))
        output: dict[str, Any] = {"implementation": outcome.output} if outcome.ok else {}
        if outcome.ok and spec.demo_inject_fault and not state.fault_injected and outcome.tree != node.tree_in:
            mutated = await ex.call(
                "inject_fault", FaultIn(task_id=task_id, repo=spec.repo, base=node.tree_in, tree=outcome.tree), TreeOut
            )
            if mutated.tree != outcome.tree:
                outcome.tree = mutated.tree
                output.update(fault_injected=True, fault_detail=mutated.detail)
        return _result(node, outcome, output)
    if kind == NodeKind.WRITE_TESTS:
        # ensemble mode: the independent tests are the point of the node, so it cannot end without writing any
        first = spec.mode == Mode.ENSEMBLE and not node.instructions
        outcome = await run_agent(
            ex, _agent_run(state, node, prompt, ScopeModel(tests_only=True), require_change=first)
        )
        return _result(node, outcome, {"tests_report": outcome.output} if outcome.ok else {})
    if kind == NodeKind.ANALYZE_FAILURE:
        outcome = await run_agent(ex, _agent_run(state, node, prompt))
        result = _result(node, outcome, {"verdicts": outcome.output.get("verdicts", [])} if outcome.ok else {})
        result.ok = True  # unclassified failures default to code defects; triage failing is not fatal
        result.tree_out = state.head
        return result
    if kind in (NodeKind.REVIEW, NodeKind.SECURITY_REVIEW):
        outcome = await run_agent(ex, _agent_run(state, node, prompt))
        result = _result(node, outcome, {"verdict": outcome.output} if outcome.ok else {})
        result.tree_out = state.head
        return result
    if kind == NodeKind.ENGINEER:
        candidate = state.candidate(node.lane)
        temperature = candidate.temperature if candidate is not None else None
        run = _agent_run(
            state,
            node,
            prompt,
            ScopeModel(unrestricted=True),
            temperature,
            require_change=not node.instructions,  # a repair may decide that nothing needs to change
        )
        outcome = await run_agent(ex, run)
        return _result(node, outcome, {"candidate": outcome.output} if outcome.ok else {})
    if kind == NodeKind.SINGLE_AGENT:
        outcome = await run_agent(ex, _agent_run(state, node, prompt, ScopeModel(unrestricted=True)))
        return _result(node, outcome, {"engineer": outcome.output} if outcome.ok else {})
    return NodeResult(node_id=node.id, ok=False, error=f"no runner for {kind}")
