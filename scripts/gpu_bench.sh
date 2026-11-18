#!/usr/bin/env bash
# The GPU benchmark plan in one command, one run at a time (runs started side by side share the model's parallel
# slots and slow each other down 5-10x; see docs/RUNBOOK.md 1.4).
#
#   bash scripts/gpu_bench.sh <env file> [check|dev|heldout|all] [label]
#
# The env file holds the ENGINEERING_AGENTS_* model settings (docs/RUNBOOK.md 1.3); the SSH tunnel must be open and Docker running.
# Phases: check (endpoint), dev (graph on the 24 development tasks), heldout (graph, linear, single on the 8 held-out
# tasks), all (check, dev, heldout). Logs go to .agents/logs/, results to evals/reports/runs/.
set -euo pipefail

env_file="${1:?usage: gpu_bench.sh <env file> [check|dev|heldout|all] [label]}"
phase="${2:-all}"
label="${3:-qwen3-coder-30b}"
cd "$(dirname "$0")/.."

set -a
# shellcheck disable=SC1090
source "$env_file"
set +a
slots="${ENGINEERING_AGENTS_LLM_MAX_CONCURRENCY:-6}"
export ENGINEERING_AGENTS_LLM_MAX_CONCURRENCY="$slots"
graph_tasks=$(( slots / 2 > 0 ? slots / 2 : 1 ))
logs=".agents/logs"
mkdir -p "$logs"
stamp="$(date +%Y%m%d-%H%M%S)"

step() {
  local name="$1"
  shift
  echo "== $(date +%H:%M:%S) $name"
  "$@" >"$logs/$stamp-$name.log" 2>&1
  tail -n 25 "$logs/$stamp-$name.log" | grep -E '"resolved"|task_success|results:|OK|FAIL' || true
}

check() {
  uv run engineering-agents llm check | tee "$logs/$stamp-check.log"
  if grep -q FAIL "$logs/$stamp-check.log"; then
    echo "the model endpoint failed the check; nothing was run" >&2
    exit 1
  fi
}

# A graph task runs its implementation and test lanes in parallel: 3 tasks fill 6 slots. Linear and single agents
# work one at a time per task.
dev() {
  step dev-graph uv run engineering-agents bench run --mode graph --suite dev --backend docker --concurrency "$graph_tasks" \
    --label "$label"
}

heldout() {
  step heldout-graph uv run engineering-agents bench run --mode graph --suite heldout --backend docker \
    --concurrency "$graph_tasks" --label "$label"
  step heldout-linear uv run engineering-agents bench run --mode linear --suite heldout --backend docker --concurrency "$slots" \
    --label "$label"
  step heldout-single uv run engineering-agents bench run --mode single --suite heldout --backend docker --concurrency "$slots" \
    --label "$label"
}

case "$phase" in
  check) check ;;
  dev) check; dev ;;
  heldout) check; heldout ;;
  all) check; dev; heldout ;;
  *) echo "unknown phase $phase" >&2; exit 2 ;;
esac
echo "== $(date +%H:%M:%S) done; logs in $logs/$stamp-*.log"
