# Software Engineering Agents — Autonomous Software Engineering Team

Software Engineering Agents turns an issue into a validated pull-request draft on a real Git repository. A **supervisor** builds and
adapts a task graph; specialised agents — **intake**, **repository analysis**, **planning**, **implementation**,
**test engineering**, **failure analysis**, **review**, **security review** — work on it in parallel where they can;
every edit becomes a commit; every claim is checked by running the code in a **sandbox**; failures are classified
and routed back to the agent that can fix them; people approve risky changes and answer questions; the result is a
branch and a PR description that maps every acceptance criterion to the test that proves it. Nothing is merged.

It ships with the means to show that it works: two purpose-built target repositories, a **32-task benchmark** with
hidden tests (plus a sealed held-out split), a **review benchmark** with seeded defects, and three orchestration
modes to compare (graph, linear, single agent).

```
  dashboard / REST ──▶ API (FastAPI) ──signals/queries──▶ Temporal ──────────────────────────────┐
        │                  │                               │ SoftwareTaskWorkflow (one per task)  │
        │ SSE events       │ read model                    │  supervisor: pure decide/apply       │
        ▼                  ▼                               │  over a typed task graph              │
   PostgreSQL ◀── events, snapshots, approvals,           └──┬───────────────────────┬──────────┘
   (projection)   transcripts, audit, benchmarks     engineering-agents-agents queue        engineering-agents-sandbox queue
                                                            │                       │
                       ┌────────────────────────────────────┴──┐         ┌──────────┴──────────────┐
                       │ agent activities: one model step or   │         │ sandbox activities:      │
                       │ one typed tool call each; idempotent  │         │ tests, lint, type check, │
                       │ (claim-check transcripts)             │         │ validation pipeline      │
                       └───────┬───────────────────────────────┘         └──────────┬──────────────┘
          model: Ollama / vLLM (GPU)              git store: bare repos,      fresh container / Job per
                                                    checkpoint commits          command: no network, non-root
```

## What makes it more than a demo

| Concern | How Software Engineering Agents handles it |
|---|---|
| **Real engineering work** | Real Git (bare-repository store, a commit per edit, merges of parallel lanes with `git merge-tree`), real file edits through typed tools, real test runs. The result is a commit on `engineering-agents/<task>` and a PR draft. |
| **Orchestration, not a pipeline** | The supervisor is a pure function over a typed graph: it runs implementation and test writing in parallel lanes, merges them, validates, sends a failing validation to the Failure Analysis agent, routes each failure class to the right agent, replans when the same failure keeps coming back, escalates when a budget runs out ([ADR-007](docs/adr/007-task-graph-and-failure-routing.md)). |
| **Durable execution** | One Temporal workflow per task; every model step and tool call is its own activity, idempotent on its position in the transcript. Kill a worker after a model call and the call is not repeated (tested) ([ADR-001](docs/adr/001-temporal-durable-execution.md), [ADR-003](docs/adr/003-claim-check-transcripts.md)). |
| **Sandboxed execution** | A fresh container per command: workspace copied in as an archive, no network, read-only image, uid 1000, all capabilities dropped, CPU / memory / process / time / output limits, Docker reached only through a socket proxy; Kubernetes Jobs in a locked-down namespace in production ([ADR-005](docs/adr/005-sandbox.md)). |
| **Validation the model cannot talk its way past** | Syntax, targeted tests, full suite, fail-to-pass for new tests, diff-aware lint and type check, test-tampering and scope checks, behavioural probes, a final run in a clean environment; the benchmark scores with hidden tests the agents never see ([ADR-006](docs/adr/006-independent-validation.md)). |
| **Safety** | Typed, per-agent tools — no shell; write scopes per subtask; protected paths; dependencies only from a local wheelhouse; dependency, schema and configuration changes need a human approval; untrusted text is fenced as data; a prompt-injection task in the benchmark ([ADR-004](docs/adr/004-typed-tools-and-permissions.md)). |
| **People in the loop** | Ambiguous issues produce concrete questions instead of guesses; approvals and answers from the dashboard or the API, recorded with who decided and why; cancel and retry. |
| **Measured, not claimed** | Task success, first-pass success, regression rate, fail-to-pass rate, localization recall@5, unnecessary edits, approval handling, injection resistance, repairs, cost, time — per mode and per model. Review precision/recall on its own benchmark. CI gates the harness with `oracle` and `noop` runs ([ADR-010](docs/adr/010-reproducible-benchmark.md)). |
| **Operable** | PostgreSQL projection of every task, API with roles, live dashboard, Prometheus metrics, OpenTelemetry traces through API → workflow → activities → model calls, Grafana dashboard, Compose, Kubernetes manifests (run on a local cluster with enforced network policies: the sandbox becomes one Kubernetes Job per command), Terraform for Azure with offline tests, configuration and image scans, CI. |

## Quickstart

**No model, one command** — the API and the dashboard on the local engine, with a scripted model replaying a full
task (parallel implementation and tests, a failing validation, triage, a targeted repair, review, delivery):

```bash
uv sync
```
```bash
uv run engineering-agents demo
```

Open http://localhost:8000, choose *New task*, repository `shopapi-coupon-max-redemptions`, paste any issue text.

**The full stack** (PostgreSQL, Temporal, API + dashboard, workers, Docker socket proxy; ~6 GB RAM for Docker):

```bash
python scripts/init_env.py
```
```bash
docker compose --profile sandbox build
```
```bash
docker compose up -d --build
```

| URL | What |
|---|---|
| http://localhost:8000 | dashboard and API (`/api/docs`) |
| http://localhost:8233 | Temporal UI: one workflow per task, every activity and retry |
| http://localhost:3001 | Grafana *Software Engineering Agents overview* (with `docker compose --profile obs up -d`) |

The same system on Kubernetes, locally (kind + Calico, the production manifests): `bash scripts/kind_local.sh up`,
then `bash scripts/kind_local.sh bench` — see [the runbook](docs/RUNBOOK.md).

Models: any OpenAI-compatible endpoint — Ollama or vLLM on a GPU, or a hosted OpenAI-compatible API, see
[the runbook](docs/RUNBOOK.md) ([ADR-008](docs/adr/008-llm-providers.md)).

## The team

| Agent | Does | Tools |
|---|---|---|
| Intake | issue → acceptance criteria, constraints, risks; asks when the issue is ambiguous | read |
| Repository analysis | candidate files, symbols, related tests, conventions (no RAG: ripgrep, AST, import graph) | read |
| Supervisor (planner) | subtasks with file scopes, criteria and dependencies; the policy validates the plan | read |
| Implementation | edits inside its subtask's scope; runs targeted tests | read, write, run |
| Test engineering | tests for every criterion, written from the specification in parallel with the code | read, write tests, run |
| Failure analysis | classifies failures the deterministic rules cannot (code vs test vs spec vs environment) | read |
| Review | diff against criteria: logic, scope creep, missing criteria, weakened tests | read |
| Security review | diff with scanner hits on added lines, dependency changes | read |
| Validation, delivery | deterministic: the validation pipeline, the clean run, the squashed commit and the PR draft | — |

## Benchmark

32 tasks on two target repositories (`targets/shopapi`, a FastAPI shop with 89 tests; `targets/ledgerlib`, an
accounting library with 72 tests): bug fixes, cross-module bugs, features, refactors, API and database changes,
security fixes (IDOR, path traversal, sort injection), performance (N+1), a dependency upgrade that needs an
approval, an ambiguous issue that needs a clarification, a prompt injection and a test-tampering trap. 24 are for
development, 8 are held out and sealed. Every task's repository is a single orphan commit; hidden tests exist only
in the evaluation sandbox.

```bash
uv run engineering-agents bench validate --backend docker
```
```bash
uv run engineering-agents bench run --mode graph --suite dev --backend docker --label <model>
```

Modes: `graph` (the system), `linear` (fixed pipeline, one generic repair), `single` (one agent, every tool),
`oracle` (the reference patch through the whole pipeline) and `noop` (no change).

<!-- RESULTS:BEGIN -->

Without a model (harness and pipeline, Docker sandbox): the self-test passes on 32/32 tasks (hidden tests fail on
every base and pass with every reference patch); `oracle` resolves every development task through the full
pipeline (24/24, including the approval and the clarification); `noop` resolves none (0/24). CI gates on both.
Model results (graph / linear / single on development, then held-out once) are produced on a rented GPU, see the
runbook.

<!-- RESULTS:END -->

### Review benchmark

16 changes built from development tasks — 10 with a seeded defect (logic ×2, scope creep ×2, weakened tests ×2,
missing criterion ×2, security ×2) and 6 clean — judged by the Review and Security agents through the pipeline's
own code path, with real validation evidence. A defect counts as found when the verdict is not *approve* and a
blocking finding points at it. The deterministic baseline (validation and scanners only, no model, Docker sandbox)
rejects 3 of the 10 defective changes — both weakened-test cases, and one missing-criterion case whose new test does
not fail on the base — and none of the 6 clean ones: logic errors, scope creep, the other missing criterion and both
security defects are the reviewers' job.

```bash
uv run engineering-agents bench review --backend docker
```

## Repository

```
src/engineering_agents/
  agents/          agent specs, prompts, agent loop, context fitting
  orchestrator/    supervisor (pure decide/apply), planning policy, PR report
  engine/          activities, the task flow, local engine, Temporal workflow/worker/client
  tools/           typed tools and per-agent policy
  sandbox/         docker, kubernetes and local backends
  validation/      the validation pipeline and probes
  analysis/        AST index and ranking, junit parsing, static checks, diff checks, security scanners
  repo/            git store and content-addressed workspaces
  llm/             openai_compat (Ollama, vLLM), fake, cassettes
  store/           files and PostgreSQL (migrations)
  api/             FastAPI app, auth, read model, engine adapters
  evals/           tasks, harness, runner, scoring, reports, review benchmark, scripted scenarios
  observability/   metrics, tracing, logging
dashboard/         React + Vite
targets/           the two target repositories and the wheelhouse
evals/             tasks (dev, heldout), review cases, authoring specs
infra/             Dockerfile, Kubernetes (kustomize), Terraform (Azure), Prometheus/Grafana/Tempo
docs/              ADRs, runbook
```

## Development

Everything the project checks runs locally with one script (Software Engineering Agents has no remote; the script is its CI):

```bash
bash scripts/verify_local.sh
```

`--quick` skips the benchmarks, `--k8s` adds three tasks through a local Kubernetes cluster. Individual pieces:

```bash
uv run pytest tests/unit tests/integration tests/e2e -m "not docker"
```
```bash
uv run pytest tests/sandbox
```
```bash
uv run ruff check src tests && uv run mypy
```

Integration tests need PostgreSQL (`docker compose up -d engineering-agents-db`, or `ENGINEERING_AGENTS_TEST_DATABASE_URL`) and run in a
throwaway schema; Temporal tests start Temporal's test server; sandbox tests need Docker and the sandbox images.

## Documents
- Architecture decisions: [docs/adr](docs/adr)
- Runbook (GPU benchmarks, Compose, Azure, operations): [docs/RUNBOOK.md](docs/RUNBOOK.md)
