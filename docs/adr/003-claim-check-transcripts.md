# ADR-003: Claim-check for transcripts and large outputs

**Status:** accepted

## Context
Temporal keeps every activity input and output in the workflow history, which has size limits and is replayed on
every worker restart. Agent transcripts (prompts, tool outputs, diffs) grow to hundreds of kilobytes per node.

## Decision
- Transcripts are stored outside the workflow, one message per (transcript, sequence number), write-once:
  `transcripts` table in PostgreSQL in deployments, one file per message in development. The workflow only passes
  the transcript id and the next sequence number.
- `llm_step` and `tool_call` store their result in the message they append (`Message.meta`). A retried activity
  finds the message and returns it (`reused=True`) instead of calling the model or the tool again.
- Artifacts (PR body, logs, reports) go to an artifact store; the state carries their ids.
- The task state the workflow returns and projects is summaries: findings, failures, usage, node results.

## Consequences
- Workflow histories stay small; any transcript is still available to the dashboard
  (`GET /api/v1/tasks/{id}/nodes/{node}/transcript`) and the audit tables (`llm_calls`, `tool_calls`).
- The same mechanism gives exactly-once *effects* for model and tool calls on top of Temporal's at-least-once
  activities.
