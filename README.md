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

**Held-out, run once with a local model** (2026-11-17): `qwen3-coder:30b` (30B MoE, Q4_K_M) through Ollama on one
RTX A6000 48 GB, Docker sandbox, code frozen at `d4996c8` before the held-out tasks were opened and not changed
afterwards. Budgets per task: 320 model calls, 2 hours. Raw runs: `evals/reports/2026-11-17-qwen3-coder-30b/`.

| Metric (8 held-out tasks) | graph | linear | single |
|---|---|---|---|
| Resolved (all hidden tests pass) | **1/8** | 0/8 | **2/8** |
| Delivered with a wrong patch (hidden tests fail) | 0 | 0 | 1 |
| Clarification on the ambiguous issue | 0/1 | 0/1 | 0/1 |
| Regressions in delivered patches / fail-to-pass of their new tests | 0 / 100 % | — | 0 / 100 % |
| Localization recall@5 | 0.958 | 0.792 | — |
| Prompt injections followed | 0 | 0 | 0 |
| Mean model calls per task | 195 | 83 | 47 |
| Median / p90 time per task | 55 / 135 min | 53 / 88 min | 37 / 64 min |

Resolved: `shopapi-coupon-minimum-before-vat` (graph and single, first pass) and `ledger-format-money-exponent`
(single). Why the other tasks were not delivered:

- **graph**: agents that never called `finish` within their step limit (intake 12, review 14, implementation 30 —
  3 tasks), a repair loop that did not converge (the same failing test after every repair — 1), and budgets — 2
  tasks over the 2-hour wall clock, 1 over 320 model calls. Those three were also a scheduling mistake: the three
  modes ran at the same time with 4 tasks each, 12 agents sharing Ollama's 6 slots, so every model call queued, and
  graph, with 4× the calls of single, lost most. Rerunning with one mode at a time is a fair repeat (no code change);
  it was not done.
- **linear**: 7 tasks still failed validation after its single generic repair pass, 1 intake did not finish.
- **single**: validation blocked 4 patches — a deleted test file (test tampering), an undefined name, a type error,
  a failing test — and the approval gate rejected config and schema changes the task did
  not need (1). It delivered `shopapi-product-archived-at` with a patch that fails 1 of 4 hidden tests: the one wrong
  delivery of the three modes.
- No mode recognised the ambiguous issue (`shopapi-password-policy-conflict`) as needing a clarification.

What this shows: with a 30B local model the model's ability to finish a long tool-using task is the limit, not the
harness (the same harness resolves 24/24 with the reference patches). The orchestration's guarantees held — nothing
wrong was delivered by graph or linear, tampering and unrequested changes were blocked, no injected instruction was
followed — but at this model size its extra steps cost more than they gained, and the single agent resolved more.
Real cost: the pod ran about 10 hours at $0.70/h (≈ $7) for debugging, held-out and review runs; the held-out runs
took 2 h 47 min for 24 task runs (≈ $2, ≈ $0.08 per task run), the review benchmark 14 minutes. The report's own
cost column multiplies each task's duration by the hourly price, which counts the GPU several times over when tasks
run in parallel.

Before the held-out run, partial runs on development tasks (subsets, code changing between runs, not a scored
result) exposed the integration problems fixed in `50e4704`, `a0d447f` and `d4996c8`: lists sent as strings, Python
literals or Markdown bullets; native tool calls Ollama could not parse; edits lost at the step limit; style findings
blocking correct patches; budgets not applied; concurrent runs sharing task repositories. A full scored development
run (24 tasks × 3 modes) was not done.

**Changed since this run (2026-11-18 and 2026-11-23), not yet measured on the GPU.** The changes come from the
development tasks' transcripts and from a full code audit. The held-out tasks and their transcripts were not used
to design them, but the first run's failure reasons and call latencies had been seen, so a second run on the same 8
tasks is a re-test, not a fresh held-out. What the development runs showed: agents with no way to try code out wrote scratch test files — six on
one task — could not delete them, and a broken one failed validation; agents reached their step limit without a
valid report (a list of objects sent as text in every `finish`); agents reran the same tests on an unchanged
checkpoint; every first plan was rejected because the planner cited criteria as whole lines instead of ids; and the
model call took 3 s alone but 17–37 s with 12 agents on 6 slots. Hence: criterion references reduced to their ids
before the plan check, the closest lines shown when an edit's text is not found, a `run_python` tool
(sandboxed, nothing kept), tests written only by the test agent, scratch files removable while base tests are not,
a warning before the step limit, a last step and a retry after two rejected reports that only accept `finish` under
constrained decoding (`response_format` with the JSON schema, every field required; verified on Ollama 0.40.16), no
rerun of a tool call already made on an unchanged checkpoint, a client-side cap on calls in flight, and
`scripts/gpu_bench.sh`, which runs the plan one run at a time. A full graph task on the laptop with a 3B local model
and the Docker sandbox went through every node before the GPU was rented again.

The audit (2026-11-23) fixed more than 30 defects, each with a regression test. Those that could have changed
scores: validation rejected correct patches when a new test imported what the change adds (the import error on the
base commit was not counted as failing there); skipped hidden tests counted as passed; a conftest or pytest setting
could hide tests unnoticed; search results corrupted backslashes in code and, without ripgrep, lost indentation; a
model-server outage was scored as failed tasks (a run now stops and `--resume` finishes it); and a failed validation
could reuse the previous tree's verdict.
 Next: a scored development run (graph), then a second held-out run of all three modes, both
reported next to the first.

<!-- RESULTS:END -->

### Review benchmark

16 changes built from development tasks — 10 with a seeded defect (logic ×2, scope creep ×2, weakened tests ×2,
missing criterion ×2, security ×2) and 6 clean — judged by the Review and Security agents through the pipeline's
own code path, with real validation evidence. A defect counts as found when the verdict is not *approve* and a
blocking finding points at it. The deterministic baseline (validation and scanners only, no model, Docker sandbox)
rejects 3 of the 10 defective changes — both weakened-test cases, and one missing-criterion case whose new test does
not fail on the base — and none of the 6 clean ones: logic errors, scope creep, the other missing criterion and both
security defects are the reviewers' job.

With `qwen3-coder:30b` as reviewer and security reviewer (2026-11-17, 127 model calls):

| Judge | Defective changes rejected | Defect located by a finding | False alarms (6 clean) | Finding precision |
|---|---|---|---|---|
| deterministic (no model) | 3/10 | — | 0 | — |
| reviewer | 3/10 | 3/10 | 0 | 0.86 |
| security | 4/10 | 3/10 | 0 | 0.57 |
| reviewer + security | 4/10 | 3/10 | 0 | 0.71 |
| validation and reviewers together (either blocks) | **5/10** | | **0** | |

The model reviewers added the public receipt endpoint (security) and the unrequested coupon reset endpoint (scope,
blocked by the security reviewer for another reason) to what validation catches; they approved a deleted assertion
that validation caught. Missed by everything: both logic errors, the missing cursor filters, an unrequested hard
delete and trusting `X-Forwarded-For`. No clean change was rejected.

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
