# ADR-007: A task graph with explicit failure routing; the supervisor is a policy

**Status:** accepted

## Context
A fixed pipeline (plan, code, test, review) is easy to build and does not show orchestration. A supervisor that is
entirely a model is hard to test and drifts.

## Decision
- The supervisor (`engineering_agents.orchestrator.supervisor`) is a pure function: `decide(state) -> RunNodes | Wait | Finish`
  and `apply(state, result)`. It owns the graph of typed nodes (intake, baseline, analyze, plan, implement,
  write_tests, merge, validate, analyze_failure, review, security_review, full_validation, deliver).
- The Planner (supervisor agent) proposes subtasks; the policy validates them (files exist, scopes are disjoint
  for parallel lanes, criteria are covered) and asks for a revision or escalates.
- Failures are classified (code defect, test defect, environment, spec conflict, pre-existing, flaky, timeout,
  static, tampering, weak tests) — deterministically where possible, by the Failure Analysis agent otherwise — and
  routed: code defects to Implementation, test defects to Test Engineering, spec conflicts to clarification or
  replanning, environment problems to escalation.
- Failures are fingerprinted. A fingerprint that keeps coming back after repairs (seen more than twice) means no
  progress: the supervisor asks for a revised plan while the plan-revision budget lasts, then escalates. Budgets
  (steps, calls, tokens, sandbox runs, repairs, review rounds, wall clock) end runaway loops.
- A round after a failed validation that changed nothing (the merged tree is the tree that failed) is not validated
  again: after a repair round the plan is revised at once, after a revised plan the task stops (added 2026-11-26).
  On the development run with a 30B model five tasks revalidated an unchanged tree, up to three times, and went on
  for up to 40 more minutes; none of them was resolved. Stopping at the first unchanged round would have cut one task
  that later reached a passing validation after a replan, so the first one replans instead.
- `linear` (fixed pipeline with one generic repair) and `single` (one agent with every tool) are kept as baselines
  on the same benchmark; `oracle` and `noop` validate the harness.
- A clarification stops the task until a person answers, so the policy decides which of the Intake agent's open
  questions reach the requester (`engineering_agents.orchestrator.clarify`, added 2026-11-26): only a missing value, two
  behaviours the issue allows, or a conflict, and only with the issue's own words that leave it open
  (`issue_quote`, matched against the issue and earlier answers). Questions about how to build the change become
  assumptions, which the engineers get with the criteria and the pull request lists. Reason: on the development run
  with a 30B model, 3 of 23 clear issues were stopped with questions such as "eager loading or explicit joins?" or
  "a base64 cursor or an opaque token?", and one with a question the issue answered. `engineering-agents bench intake` runs only
  the intake on the development tasks to measure this in minutes.

## Consequences
- Branching is unit-tested without a model (`tests/unit/test_supervisor.py`) and end to end with a scripted model
  (the coupon scenario: parallel implementation and tests, a failing validation, triage, a targeted repair).
- "Why multi-agent?" is answered by measuring graph against linear and single, not by assertion.
