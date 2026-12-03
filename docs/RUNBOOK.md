# Runbook

## 1. Model benchmarks on a rented GPU (RunPod + Ollama, SSH tunnel)

Software Engineering Agents runs on the laptop (local engine, Docker sandbox); only the model runs on the GPU. The laptop reaches it
through an SSH tunnel, so the model endpoint is never exposed to the internet.

### 1.1 Pod
- GPU: 1× 80 GB (A100 / H100) to compare a ~30B coding model with a ~120B one; a 48 GB card (L40S, RTX 6000 Ada)
  is enough for the ~30B model alone.
- Template: a PyTorch / CUDA Ubuntu image; container disk ≥ 120 GB (model weights).
- Connect: *SSH over exposed TCP* (RunPod shows `ssh root@<ip> -p <port> -i ~/.ssh/id_ed25519`). The public key of
  the laptop (`~/.ssh/id_ed25519.pub`) must be in the RunPod account settings before the pod starts.

### 1.2 On the pod
```bash
curl -fsSL https://ollama.com/install.sh | OLLAMA_VERSION=0.40.17 sh
```
(the version the structured final answers were verified on, with every agent's schema)
```bash
cat > /root/serve.sh <<'EOF'
#!/bin/bash
export OLLAMA_HOST=127.0.0.1:11434 OLLAMA_CONTEXT_LENGTH=65536 OLLAMA_NUM_PARALLEL=6 OLLAMA_FLASH_ATTENTION=1 OLLAMA_KV_CACHE_TYPE=q8_0 OLLAMA_KEEP_ALIVE=-1
exec ollama serve > /root/ollama.log 2>&1
EOF
chmod +x /root/serve.sh
setsid /root/serve.sh < /dev/null > /dev/null 2>&1 &
```
(`setsid` keeps the server running after the SSH session closes. To restart it, do not use
`pkill -f "ollama serve"` over SSH: the pattern also matches the SSH session's own command line and closes it.)
```bash
ollama pull qwen3-coder:30b
```
Candidates (confirm the exact tags in the Ollama library on the day; prefer models with native tool calling):
`qwen3-coder:30b` (MoE, fast, strong tool use) as the main model, `gpt-oss:120b` on an 80 GB card as the second
data point. Context: Ollama silently drops the start of a prompt that exceeds its window, so Software Engineering Agents measures every
request and shortens the oldest tool outputs to fit `ENGINEERING_AGENTS_LLM_CONTEXT_TOKENS` (keep it equal to
`OLLAMA_CONTEXT_LENGTH`). `OLLAMA_NUM_PARALLEL` must cover the parallel lanes × benchmark concurrency.

### 1.3 On the laptop
Tunnel (keep it open in its own terminal; it reconnects by itself when the connection drops, and model calls retry
for about a minute, which covers a reconnect):
```bash
bash scripts/tunnel.sh <ip> <port>
```
Check it:
```bash
curl -s http://localhost:11435/v1/models
```
Point Software Engineering Agents at it (in `.env`, or exported for the session):
```
ENGINEERING_AGENTS_LLM_PROVIDER=openai_compat
ENGINEERING_AGENTS_OPENAI_BASE_URL=http://localhost:11435/v1
ENGINEERING_AGENTS_OPENAI_API_KEY=ollama
ENGINEERING_AGENTS_MODEL_STRONG=qwen3-coder:30b
ENGINEERING_AGENTS_MODEL_FAST=qwen3-coder:30b
ENGINEERING_AGENTS_OPENAI_TOOL_MODE=native
ENGINEERING_AGENTS_LLM_CONTEXT_TOKENS=65536
ENGINEERING_AGENTS_LLM_MAX_CONCURRENCY=6
ENGINEERING_AGENTS_GPU_COST_PER_HOUR=<the pod's $/h>
```
`ENGINEERING_AGENTS_LLM_MAX_CONCURRENCY` equals `OLLAMA_NUM_PARALLEL`: more calls in flight than the server has slots only queue
and evict each other's prompt cache.

Then check the endpoint (it must answer, call a tool with valid arguments, give a structured final answer that
matches a nested schema, and the speed is printed):
```bash
uv run engineering-agents llm check
```
If the model answers without a native tool call, use `ENGINEERING_AGENTS_OPENAI_TOOL_MODE=json`; both modes are tested end to
end against an OpenAI-compatible server (`tests/e2e/test_openai_compat.py`).

Docker Desktop must be running (sandbox images built with `uv run engineering-agents sandbox build`). The Compose stack is not
needed for benchmark runs; stop it to free memory.

### 1.4 Order of runs
The whole plan runs with one command, one run after the other, and stops at once if the endpoint check fails:
```bash
bash scripts/gpu_bench.sh <env file> all qwen3-coder-30b
```
Phases: `check`, `smoke` (one real task, up to an hour), `intake` (the intake alone on the development tasks),
`dev` (graph on the 24 development tasks), `heldout` (graph, linear and single on the 8 held-out tasks), `review` (the
review benchmark with the model as judge), `all`.

Ensemble mode ([ADR-012](adr/012-ensemble-of-independent-engineers.md)) has its own plan:
```bash
bash scripts/gpu_bench.sh <env file> ensemble qwen3-coder-30b
```
`ensemble-smoke` (one development task), `ensemble-dev` (the 24 development tasks), `ensemble-fresh` (the 8 fresh
held-out tasks, then the single agent on them as the baseline), `ensemble-fresh2` (the same on the second fresh set). An ensemble task runs three engineers and the test
agent at the same time, so the script runs (slots + 3) / 4 tasks at once. Give it room in the env file:
`ENGINEERING_AGENTS_BUDGET_LLM_CALLS=480`, `ENGINEERING_AGENTS_BUDGET_SANDBOX_RUNS=250`,
`ENGINEERING_AGENTS_BUDGET_TOKENS=9000000`, `ENGINEERING_AGENTS_BUDGET_TOOL_CALLS=900` (the run file records the budgets). Run nothing else heavy on the laptop's
Docker meanwhile: a task validates three changes and cross-checks them in parallel sandboxes.
Logs in `.agents/logs/`. Keep the laptop awake and on power for the whole run: if it sleeps, the tunnel drops and the
pod is billed while nothing runs.

If the model server or the sandbox goes down, model calls retry for about a minute; after that the run stops (exit
3), keeps the finished tasks and prints the command that continues it. `--resume <run-id>` uses the run's saved mode,
tasks and budgets, refuses a different code version or model, and repeats only the tasks without a result, from a
clean repository.

Time, measured on 2026-11-24 to 26 with one A40 and `qwen3-coder:30b` (budgets 320 model calls, 150 sandbox runs,
2 hours per task): the smoke task 54 minutes; the dev phase about 10 hours (graph tasks take 20–120 minutes each;
model calls ~9–14 s median and 70–90 s at p90 with 6 slots busy); held-out graph about 2.5 hours, linear 1 hour,
single half an hour; the review benchmark 13 minutes. About 15 hours for `all`. The earlier estimate (4 hours, from a
single 9-minute task) was far too low.

Cost guards: every `bench run` prints an estimate first (tasks × the measured minutes per task for its mode ÷ the
effective concurrency × `ENGINEERING_AGENTS_GPU_COST_PER_HOUR`); read it before renting. `--max-hours H` (in `gpu_bench.sh`:
`ENGINEERING_AGENTS_BENCH_MAX_HOURS` in the env file) stops a run after H hours: the tasks in flight are cancelled, the finished ones
stay, and `--resume` continues. The `intake` phase (`engineering-agents bench intake`) measures the intake alone in minutes.
Before terminating a pod, copy its server log if the run is to be analysed: `scp -P <port> root@<ip>:/root/ollama.log
.agents/logs/ollama-<date>.log`.

To stop for the night and continue on another pod: stop the plan (its finished tasks are already saved in the run
file), close the tunnel, terminate the pod, and do not commit or change `src/`, `evals/tasks`, `evals/review_cases`,
`targets` or `sandbox` in between (the code version is the commit). On the new pod repeat 1.2 and 1.3, then
`uv run engineering-agents bench run --resume <run-id> --backend docker --concurrency <as before>` for the unfinished run and
the remaining phases of `gpu_bench.sh` one by one.

The steps one by one:
1. Smoke test, one task end to end:
   ```bash
   uv run engineering-agents bench run --mode graph --id shopapi-coupon-max-redemptions --backend docker --label smoke
   ```
2. Development suite, every orchestration mode (same model):
   ```bash
   uv run engineering-agents bench run --mode graph --suite dev --backend docker --concurrency 3 --label qwen3-coder-30b
   ```
   then `--mode linear` and `--mode single`. Interrupted runs continue with `--resume <run-id>`.
3. Review benchmark with the model as reviewer and security reviewer:
   ```bash
   uv run engineering-agents bench review --backend docker --concurrency 3 --label qwen3-coder-30b
   ```
   Intake only, on the development tasks (does it ask for a clarification exactly when the issue needs it; about
   10 model calls per task, minutes instead of hours; it prints what was asked, what the policy did not ask and why):
   ```bash
   uv run engineering-agents bench intake --concurrency 6 --label qwen3-coder-30b
   ```
4. Held-out suite, once per configuration, after every change to prompts or policy is frozen:
   ```bash
   uv run engineering-agents bench run --mode graph --suite heldout --backend docker --concurrency 3 --label qwen3-coder-30b
   ```
5. Report (a Markdown table). Name the exact run files: a wildcard also matches partial and earlier runs. Adding
   `--readme RESULTS` replaces the whole results section of the README, including the written analysis:
   ```bash
   uv run engineering-agents bench report evals/reports/runs/<graph run>.json evals/reports/runs/<linear run>.json evals/reports/runs/<single run>.json
   ```
6. Terminate the pod (a stopped pod still bills its disk).

Run the modes one after another, not at the same time: every task's agents share the model's parallel slots, so
the sum of `--concurrency` over the runs in progress should stay at or below `OLLAMA_NUM_PARALLEL`. On 2026-11-17
the three held-out modes ran together with 4 tasks each (12 agents on 6 slots); model calls queued and graph, the
mode with the most calls, lost 3 tasks to its wall-clock and call budgets.

Rules: never change prompts, policies or budgets because of a held-out result; a change means a new development
run first and a new held-out run afterwards, both reported.

### 1.5 If something goes wrong
| Symptom | Check |
|---|---|
| `connection refused` on 11435 | the tunnel terminal; `ollama serve` still running on the pod (`tail /root/ollama.log`) |
| every task escalates at intake | `curl` the endpoint; the model tag in `ENGINEERING_AGENTS_MODEL_*` exactly as `ollama list` shows it |
| tool calls arrive as text | `ENGINEERING_AGENTS_OPENAI_TOOL_MODE=json` (the JSON tool protocol) for models without native tools |
| long pauses, then timeouts | `OLLAMA_NUM_PARALLEL` too low for the concurrency; lower `--concurrency` or raise it |
| `structured_ok=False` in the check | the server ignores `response_format`; the forced `finish` then relies on the prompt alone (see the notes) |
| out of GPU memory | smaller context (`OLLAMA_CONTEXT_LENGTH=32768`), `OLLAMA_KV_CACHE_TYPE=q4_0`, fewer parallel slots |

## 2. Local stack (Docker Compose)
```bash
python scripts/init_env.py
```
```bash
docker compose --profile sandbox build
```
```bash
docker compose up -d --build
```
Dashboard and API on http://localhost:8000 (API docs at `/api/docs`), Temporal UI on http://localhost:8233.
`docker compose --profile obs up -d` adds Prometheus (:9091), Grafana (:3001, dashboard *Software Engineering Agents overview*) and
Tempo; set `ENGINEERING_AGENTS_OTEL_ENDPOINT=http://tempo:4317` in `.env` for traces.

Register a repository and start a task (API keys: `ENGINEERING_AGENTS_API_KEYS=key:role,...`; empty means no authentication,
for local use only):
```bash
curl -X POST localhost:8000/api/v1/repositories -H 'content-type: application/json' -d '{"name":"shopapi","source":"/app/targets/shopapi"}'
```

## 3. Kubernetes locally (kind)
The production manifests on a local cluster, with Calico so NetworkPolicies are enforced (kind's default network
plugin ignores them — the sandbox's isolation must not be tested without enforcement):
```bash
docker compose build engineering-agents-worker engineering-agents-api && uv run engineering-agents sandbox build
```
```bash
bash scripts/kind_local.sh up
```
```bash
bash scripts/kind_local.sh bench
```
`up` creates the cluster, loads the images, applies `infra/kubernetes/overlays/local` (in-cluster PostgreSQL and
Temporal, one replica each) and runs the migration; `bench` runs the oracle benchmark as a Job: workflows on the
workers, every sandbox command and every hidden-test evaluation as a Job in `engineering-agents-sandbox`. `down` deletes it.

## 4. Azure (AKS)
1. `cd infra/terraform`, copy `terraform.tfvars.example` to `terraform.tfvars` and set `admin_ip_ranges` (your
   public IP): the AKS API server and Key Vault accept nothing else. `terraform init && terraform test` (offline
   checks of the security settings), then `terraform apply` (resource group, VNet, AKS with Entra ID + Azure RBAC,
   no local accounts, user-assigned identities, workload identity and Azure network policy, ACR, PostgreSQL Flexible
   Server on a private subnet, Key Vault with the database URL and generated API keys). `kubectl` access goes
   through `kubelogin` (see the `get_credentials` output).
2. Put the model key in Key Vault by hand: `az keyvault secret set --vault-name <vault> --name <model key secret> --value <key>` (the secret name is in `infra/kubernetes/overlays/azure/external-secrets.yaml`).
3. Build and push the images (`engineering-agents/control`, `engineering-agents/worker`, `engineering-agents-sandbox-shopapi`, `engineering-agents-sandbox-ledgerlib`)
   to the ACR (`az acr build` or `docker push`).
4. Install the cluster add-ons: ingress-nginx, cert-manager, External Secrets Operator, Temporal (Helm chart on the
   `temporal` / `temporal_visibility` databases Terraform created, or Temporal Cloud).
5. Fill the `CHANGE` values in `infra/kubernetes/overlays/azure` from `terraform output`, then
   `kubectl apply -k infra/kubernetes/overlays/azure`.
6. The API keys are in Key Vault (`engineering-agents-api-keys`).

## 5. Checking everything (locally)
`bash scripts/verify_local.sh` runs every check of the project on this machine — lint, types, unit / integration /
end-to-end tests, the Docker sandbox's isolation, the harness self-test, the oracle / no-op / review benchmarks and
their gate, the dashboard build, image and configuration scans, Terraform tests, manifests, scripts. Logs go to
`.agents/verify/`. `--quick` skips the benchmarks; `--k8s` adds the Kubernetes check.

## 6. Operations
- Health: `/healthz` (process), `/readyz` (store, engine, authentication configured).
- A stuck task: Temporal UI → the `task-<id>` workflow history shows the last activity and its retries; cancel from
  the dashboard (or `POST /api/v1/tasks/<id>/cancel`).
- Database migrations run as the `engineering-agents migrate` job before the API and workers start.
