# ADR-002: Content-addressed workspaces and checkpoint commits

**Status:** accepted

## Context
Activities of one task run on whichever worker picks them up. A worker's disk is not the source of truth, and an
edit made by an activity that is retried must not be applied twice.

## Decision
- Repositories live in a store of bare repositories (`engineering_agents.repo.store.RepoStore`, a shared volume).
- A workspace is a plain directory materialised from a commit with a private index (`GIT_INDEX_FILE`), never a
  long-lived checkout. Every node gets `tree_in` (a commit) and returns `tree_out`.
- After every edit the workspace is turned into a *checkpoint commit* written straight into the store. Checkpoints
  use a fixed author date, so the same edit on the same parent yields the same SHA: a retried tool call finds the
  work it already did.
- Parallel subtasks run on separate lanes; `merge_lanes` merges their checkpoints with `git merge-tree
  --write-tree` (no working directory). Conflicts route back to the supervisor.
- Delivery squashes the integration head onto the base into one commit on `engineering-agents/<task>`; the PR draft is an
  artifact. Nothing is merged (ADR-011).

## Alternatives
- A worktree per task on one machine: simple, but ties a task to a host and loses work on a crash.

## Consequences
- Workers are stateless; any worker can resume any task. Every edit is auditable as a commit (`tree_in` /
  `tree_out` are recorded on each tool call).
- Validation results can be cached per tree SHA.
