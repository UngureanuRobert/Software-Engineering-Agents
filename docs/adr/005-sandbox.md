# ADR-005: A fresh sandbox per command

**Status:** accepted

## Context
Software Engineering Agents executes code an agent just wrote, against tests an agent just wrote. That code is untrusted.

## Decision
- Every command runs in a new container (Docker) or Job (Kubernetes) from a per-repository image; the workspace is
  copied in as a tar archive, never bind-mounted, so the command cannot change the source of truth.
- Docker: no network, read-only root filesystem, `/tmp` tmpfs, an anonymous volume for `/workspace`, uid 1000,
  `cap-drop ALL`, `no-new-privileges`, CPU / memory / pids limits, a wall-clock timeout, bounded output. The
  container is removed afterwards. Workers reach Docker only through a socket proxy that allows containers and
  images, not exec, swarm or system calls.
- Kubernetes: one Job per command in the `engineering-agents-sandbox` namespace (Pod Security "restricted", deny-all
  NetworkPolicy, ResourceQuota, LimitRange); the archive travels in a short-lived Secret unpacked by an init
  container. The sandbox worker's service account can only create and delete Jobs and Secrets there.
- Archives are normalised at the boundary: regular files and directories only, relative paths, owned by the
  sandbox user with explicit directory entries.
- Images carry the repository's pinned dependencies, the checking tools and an offline wheelhouse; nothing is
  downloaded while a task runs.
- A local backend (virtualenvs, no isolation) exists for tests and development only and must be enabled
  explicitly.

## Consequences
- The same behaviour on Linux, Docker Desktop and inside Compose (no host path translation).
- `tests/sandbox/test_docker_isolation.py` checks each property. One of them is a regression found by running the
  stack in containers: directories created implicitly during extraction were root-owned, so `compileall` could not
  write `__pycache__`. On a Windows host the problem was hidden; normalising archives fixed it everywhere.
- Per-command containers cost ~1 s of start-up; validation batches commands (lint, type check and tests are
  separate runs, a full suite is one run).
