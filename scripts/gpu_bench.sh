#!/usr/bin/env bash
# The GPU benchmark plan in one command, one run at a time (runs started side by side share the model's parallel
# slots and slow each other down 5-10x; see docs/RUNBOOK.md 1.4).
#
#   bash scripts/gpu_bench.sh <env file> [check|smoke|intake|dev|heldout|review|all|ensemble|ensemble-smoke|ensemble-dev|ensemble-fresh|ensemble-fresh2] [label]
#
# The env file holds the ENGINEERING_AGENTS_* model settings (docs/RUNBOOK.md 1.3); the SSH tunnel must be open and Docker running.
# Phases: check (endpoint), smoke (one development task, up to an hour), intake (the intake alone on the development
# tasks, minutes), dev (graph on the 24 development tasks, about 10 hours on an A40), heldout (graph, linear, single on
# the 8 held-out tasks, about 4 hours), review (the review benchmark with the model as judge), all (check, smoke, dev,
# heldout, review). Ensemble mode (docs/adr/012): ensemble-smoke (one development task), ensemble-dev (the 24
# development tasks), ensemble-fresh (the 8 fresh held-out tasks, then the single agent on them as the baseline),
# ensemble (check and all three); ensemble-fresh2 (the second fresh held-out set, ensemble then single). Every
# benchmark run prints its time and cost estimate first; ENGINEERING_AGENTS_BENCH_MAX_HOURS in the env file
# caps each run (it stops, exit 3, and --resume continues it). Logs go to .agents/logs/, results to
# evals/reports/runs/. If the model server or the sandbox goes down the run stops (exit 3) and prints the --resume
# command; nothing is scored as a failure of the agents.
set -euo pipefail

env_file="${1:?usage: gpu_bench.sh <env file> [check|smoke|intake|dev|heldout|review|all] [label]}"
phase="${2:-all}"
label="${3:-qwen3-coder-30b}"
[ -f "$env_file" ] || { echo "no such env file: $env_file" >&2; exit 2; }
env_file="$(cd "$(dirname "$env_file")" && pwd)/$(basename "$env_file")"
cd "$(dirname "$0")/.."

set -a
# shellcheck disable=SC1090
source "$env_file"
set +a
slots="${ENGINEERING_AGENTS_LLM_MAX_CONCURRENCY:-6}"
export ENGINEERING_AGENTS_LLM_MAX_CONCURRENCY="$slots"
graph_tasks=$(( slots / 2 > 0 ? slots / 2 : 1 ))
candidates="${ENGINEERING_AGENTS_CANDIDATES:-3}"
# an ensemble task runs its engineers and the test agent at the same time; its other steps use one slot
ensemble_tasks=$(( (slots + candidates) / (candidates + 1) ))
cap=()
if [ -n "${ENGINEERING_AGENTS_BENCH_MAX_HOURS:-}" ]; then cap=(--max-hours "$ENGINEERING_AGENTS_BENCH_MAX_HOURS"); fi
logs=".agents/logs"
mkdir -p "$logs"
stamp="$(date +%Y%m%d-%H%M%S)"

step() {
  local name="$1" status=0
  shift
  echo "== $(date +%H:%M:%S) $name"
  "$@" >"$logs/$stamp-$name.log" 2>&1 || status=$?
  grep -E '^(estimate:|results:|INTERRUPTED|fix it|STOP )' "$logs/$stamp-$name.log" || true
  if [ "$status" -ne 0 ]; then
    echo "$name stopped (exit $status); log: $logs/$stamp-$name.log" >&2
    tail -n 5 "$logs/$stamp-$name.log" >&2
    exit "$status"
  fi
}

check() {
  uv run engineering-agents llm check | tee "$logs/$stamp-check.log"
  if grep -q FAIL "$logs/$stamp-check.log"; then
    echo "the model endpoint failed the check; nothing was run" >&2
    exit 1
  fi
}

# One real task through the whole system before the long runs: a broken setup costs minutes instead of hours.
smoke() {
  step smoke uv run engineering-agents bench run --mode graph --id shopapi-coupon-max-redemptions --backend docker \
    --label "$label-smoke" ${cap[@]+"${cap[@]}"}
}

# The intake alone on the development tasks: does it ask for a clarification exactly when the issue needs it?
intake() {
  step intake uv run engineering-agents bench intake --concurrency "$slots" --label "$label"
}

# A graph task runs its implementation and test lanes in parallel: 3 tasks fill 6 slots. Linear and single agents
# work one at a time per task.
dev() {
  step dev-graph uv run engineering-agents bench run --mode graph --suite dev --backend docker --concurrency "$graph_tasks" \
    --label "$label" ${cap[@]+"${cap[@]}"}
}

heldout() {
  step heldout-graph uv run engineering-agents bench run --mode graph --suite heldout --backend docker \
    --concurrency "$graph_tasks" --label "$label" ${cap[@]+"${cap[@]}"}
  step heldout-linear uv run engineering-agents bench run --mode linear --suite heldout --backend docker --concurrency "$slots" \
    --label "$label" ${cap[@]+"${cap[@]}"}
  step heldout-single uv run engineering-agents bench run --mode single --suite heldout --backend docker --concurrency "$slots" \
    --label "$label" ${cap[@]+"${cap[@]}"}
}

ensemble_smoke() {
  step ensemble-smoke uv run engineering-agents bench run --mode ensemble --id shopapi-coupon-max-redemptions     --backend docker --label "$label-smoke" ${cap[@]+"${cap[@]}"}
}

ensemble_dev() {
  step ensemble-dev uv run engineering-agents bench run --mode ensemble --suite dev --backend docker     --concurrency "$ensemble_tasks" --label "$label" ${cap[@]+"${cap[@]}"}
}

ensemble_fresh() {
  step fresh-ensemble uv run engineering-agents bench run --mode ensemble --suite fresh --backend docker     --concurrency "$ensemble_tasks" --label "$label" ${cap[@]+"${cap[@]}"}
  step fresh-single uv run engineering-agents bench run --mode single --suite fresh --backend docker     --concurrency "$slots" --label "$label" ${cap[@]+"${cap[@]}"}
}

ensemble_fresh2() {
  step fresh2-ensemble uv run engineering-agents bench run --mode ensemble --suite fresh2 --backend docker \
    --concurrency "$ensemble_tasks" --label "$label" ${cap[@]+"${cap[@]}"}
  step fresh2-single uv run engineering-agents bench run --mode single --suite fresh2 --backend docker \
    --concurrency "$slots" --label "$label" ${cap[@]+"${cap[@]}"}
}

review() {
  step review uv run engineering-agents bench review --backend docker --concurrency "$graph_tasks" --label "$label"
}

case "$phase" in
  check) check ;;
  smoke) check; smoke ;;
  intake) check; intake ;;
  dev) check; dev ;;
  heldout) check; heldout ;;
  review) check; review ;;
  all) check; smoke; dev; heldout; review ;;
  ensemble-smoke) check; ensemble_smoke ;;
  ensemble-dev) check; ensemble_dev ;;
  ensemble-fresh) check; ensemble_fresh ;;
  ensemble-fresh2) check; ensemble_fresh2 ;;
  ensemble) check; ensemble_smoke; ensemble_dev; ensemble_fresh ;;
  *) echo "unknown phase $phase" >&2; exit 2 ;;
esac
echo "== $(date +%H:%M:%S) done; logs in $logs/$stamp-*.log"
