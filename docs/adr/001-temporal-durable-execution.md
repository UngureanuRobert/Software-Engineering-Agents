# ADR-001: Temporal for durable execution, one workflow per task

**Status:** accepted

## Context
A task runs for minutes to an hour: dozens of model calls, tool calls and sandbox runs, waits of hours for a human
approval or a clarification. Workers crash, get redeployed, lose their network. Nothing that already happened may
happen twice (a model call costs money; a tool call edits code), and nothing may be lost.

## Decision
- Every task is a Temporal workflow (`SoftwareTaskWorkflow`). The workflow body is the same pure orchestration
  function the local engine runs (`engineering_agents.engine.flow.run_task`): decide, run the ready nodes, apply their results.
- Every model step and every tool call is its own activity (`llm_step`, `tool_call`), as are validation runs,
  merges, delivery and event projection. Fine-grained activities make a crash cost one step, not one agent run.
- Activities are idempotent on their position (task, node, sequence number): a retried step returns the stored
  result instead of calling the model or the tool again (`Message.meta`, see ADR-003).
- People talk to the workflow through signals (`approve`, `answer`, `decline_clarification`, `cancel`) and read it
  through a query (`state`); the API turns REST calls into those.
- Three task queues: `engineering-agents-workflows`, `engineering-agents-agents` (model and non-executing tool activities) and
  `engineering-agents-sandbox` (anything that runs code). Only sandbox workers have a container runtime.
- A local engine runs the identical workflow code in-process for tests, the demo and benchmark runs without a
  Temporal server.

## Alternatives
- A state machine on PostgreSQL (what Incident Response Agents does): full control, but leases, heartbeats, retries, timers and
  history browsing are code to write and test again. Building Software Engineering Agents on Temporal makes the two projects a direct
  comparison of the approaches.
- Celery / RQ: no durable workflow state, no signals or timers.
- LangGraph checkpointing: checkpoints the graph, not the side effects; no worker fleet, no task queues.

## Consequences
- Workflow code must stay deterministic: no I/O, clocks or randomness outside activities (`ex.now()` maps to
  `workflow.now()`); the supervisor is a pure function (`engineering_agents.orchestrator.supervisor`), which also makes it unit
  testable without any engine.
- Tested: `tests/e2e/test_temporal.py` kills a worker after a model call and checks the call is not repeated; the
  Compose stack runs the benchmark through Temporal with containerised workers.
