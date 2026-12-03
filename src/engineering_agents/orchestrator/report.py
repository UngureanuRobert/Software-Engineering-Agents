"""The pull-request draft: what changed, why, and the evidence that it works (pure formatting from the state)."""

from __future__ import annotations

from engineering_agents.domain.models import Mode, TaskState


def pr_title(state: TaskState) -> str:
    title = state.spec.title or (state.intake.summary if state.intake else "") or state.spec.issue.splitlines()[0]
    return title.strip()[:120]


def pr_body(state: TaskState) -> str:
    lines = [f"## {pr_title(state)}", ""]
    if state.intake is not None:
        lines += [state.intake.summary, "", "### Acceptance criteria", ""]
        if state.spec.mode == Mode.ENSEMBLE:
            # the test agent's criteria map names the independent tests, which are not part of this change
            lines += [f"- {c.id}: {c.text}" for c in state.intake.criteria]
            added = state.validation.new_tests if state.validation else []
            if added:
                lines += ["", "Tests added or changed by this change:"]
                lines += [f"- `{t}`" for t in added[:30]]
                if len(added) > 30:
                    lines.append(f"- ... and {len(added) - 30} more")
        else:
            tests_map = state.tests_report.criteria_map if state.tests_report else {}
            lines += ["| Criterion | Tests |", "|---|---|"]
            for criterion in state.intake.criteria:
                tests = ", ".join(f"`{t}`" for t in tests_map.get(criterion.id, [])) or "—"
                lines.append(f"| {criterion.id}: {criterion.text} | {tests} |")
        lines.append("")
        if state.intake.assumptions:
            lines += ["### Decisions taken without asking", ""]
            lines += [f"- {a}" for a in state.intake.assumptions]
            lines.append("")
    if state.set_aside_tests:
        lines += [
            "### Tests set aside",
            "",
            "Written by the team for this change; each kept failing after a repair while everything else passed, so",
            "the orchestrator took it out. Check whether the test or the code is wrong:",
            "",
        ]
        lines += [f"- `{t}`" for t in state.set_aside_tests]
        lines.append("")
    chosen = state.candidate(state.chosen) if state.chosen else None
    if chosen is not None:
        valid = [c for c in state.candidates if c.validation is not None and c.validation.ok]
        lines += [
            "### How this change was chosen",
            "",
            f"{len(state.candidates)} engineers resolved the issue independently; {len(valid)} change(s) passed "
            f"validation. This is `{chosen.lane}`.",
        ]
        if state.blind_informative:
            passed = sum(1 for t in state.blind_informative if t in chosen.blind_passed)
            lines.append(
                f"Independent tests written from the specification (not included in the change): {passed} of "
                f"{len(state.blind_informative)} pass on it; {len(state.blind_suspect)} fail on every candidate."
            )
        lines.append("")
    if state.plan is not None:
        lines += ["### Plan", ""]
        lines += [f"- **{s.id}** ({s.kind}): {s.goal}" for s in state.plan.subtasks]
        lines.append("")
    for title, report in (("Validation", state.validation), ("Clean-environment validation", state.full_validation)):
        if report is None:
            continue
        lines += [f"### {title} (`{report.tree[:10]}`)", ""]
        lines += [f"- {'✅' if s.ok else '❌'} {s.name}: {s.summary}" for s in report.stages]
        if report.fail_to_pass:
            lines.append(f"- New tests that fail on the base commit and pass now: {len(report.fail_to_pass)}")
        lines.append("")
    if state.review is not None:
        lines += ["### Review", "", f"Verdict: **{state.review.verdict}** — {state.review.summary}", ""]
        lines += [f"- [{f.severity}] {f.file}:{f.line} {f.message}" for f in state.review.findings]
        lines.append("")
    if state.disputed_findings:
        lines += [
            "### Review findings the engineer disputed",
            "",
            "The engineer changed nothing for these and explained why; the reviewers kept them after reading the",
            "answer. The change passes every independent test that another implementation agrees with. Please check:",
            "",
        ]
        lines += [f"- {f}" for f in state.disputed_findings]
        if state.engineer_reply:
            lines += ["", "The engineer's answer:", "", "> " + state.engineer_reply[:1500].replace("\n", "\n> ")]
        lines.append("")
    if state.security is not None:
        lines += ["### Security review", "", f"Verdict: **{state.security.verdict}** — {state.security.summary}", ""]
    if state.approvals:
        lines += ["### Approvals", ""]
        lines += [f"- {a.kind}: **{a.status}** by {a.decided_by or '—'} {a.reason}" for a in state.approvals]
        lines.append("")
    u = state.usage
    lines += [
        "### Run",
        "",
        f"- Mode: {state.spec.mode.value}; nodes: {len(state.nodes)}; repairs: {u.repairs}; review rounds: "
        f"{u.review_rounds}; plan revisions: {u.plan_revisions}",
        f"- LLM calls: {u.llm_calls}; tokens: {u.tokens}; cost: ${u.cost_usd:.4f}; tool calls: {u.tool_calls}; "
        f"sandbox runs: {u.sandbox_runs}",
        "",
        "_Prepared by Software Engineering Agents. Not merged: a maintainer reviews and merges._",
    ]
    return "\n".join(lines)
