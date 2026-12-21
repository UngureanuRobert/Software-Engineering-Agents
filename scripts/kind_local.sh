#!/usr/bin/env bash
# Software Engineering Agents on a local Kubernetes cluster (kind + Calico, so NetworkPolicies are enforced), with the production
# manifests through infra/kubernetes/overlays/local.
#
#   scripts/kind_local.sh up        create the cluster (if needed), load the images, deploy, migrate
#   scripts/kind_local.sh bench [id...]  run the oracle benchmark (dev suite, or these tasks) as a Job
#   scripts/kind_local.sh down      delete the cluster
#
# Needs: docker, kubectl, kind (KIND=/path/to/kind if it is not on PATH), the images built
# (docker compose build engineering-agents-worker engineering-agents-api && uv run engineering-agents sandbox build).
set -euo pipefail

KIND="${KIND:-kind}"
CLUSTER="${CLUSTER:-engineering-agents}"
CTX="kind-${CLUSTER}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
IMAGES=(engineering-agents/control:1.0.0 engineering-agents/worker:1.0.0 engineering-agents-sandbox-shopapi:latest engineering-agents-sandbox-ledgerlib:latest
        postgres:16-alpine temporalio/temporal:1.10.1)
CALICO="https://raw.githubusercontent.com/projectcalico/calico/v3.29.1/manifests/calico.yaml"

kc() { kubectl --context "$CTX" "$@"; }

load_images() {
  local dir
  dir="$(mktemp -d)"
  for image in "${IMAGES[@]}"; do
    # a fresh machine (a CI runner) has the PostgreSQL and Temporal images only after a pull
    docker image inspect "$image" >/dev/null 2>&1 || docker pull --platform linux/amd64 "$image"
    # single-platform export: Docker Desktop's multi-platform images do not import into kind directly
    docker save --platform linux/amd64 -o "$dir/image.tar" "$image"
    "$KIND" load image-archive --name "$CLUSTER" "$dir/image.tar" >/dev/null
    echo "loaded $image"
  done
  rm -f "$dir/image.tar"
  rmdir "$dir"
}

up() {
  if ! "$KIND" get clusters | grep -qx "$CLUSTER"; then
    "$KIND" create cluster --name "$CLUSTER" --config "$ROOT/infra/kubernetes/overlays/local/kind.yaml"
    kc apply -f "$CALICO" >/dev/null
    kc rollout status daemonset/calico-node -n kube-system --timeout=600s
    kc wait --for=condition=Ready node --all --timeout=300s
  fi
  load_images
  # Jobs are immutable and the development database is not persistent: the migration runs again on every "up"
  kc delete job engineering-agents-migrate-1-0-0 -n engineering-agents --ignore-not-found >/dev/null
  kc apply -k "$ROOT/infra/kubernetes/overlays/local" >/dev/null
  kc rollout status deployment/postgres -n engineering-agents-deps --timeout=300s
  kc rollout status deployment/temporal -n engineering-agents-deps --timeout=300s
  if ! kc wait --for=condition=complete job/engineering-agents-migrate-1-0-0 -n engineering-agents --timeout=180s; then
    # it may have exhausted its retries while PostgreSQL was starting
    kc delete job engineering-agents-migrate-1-0-0 -n engineering-agents >/dev/null
    kc apply -k "$ROOT/infra/kubernetes/overlays/local" >/dev/null
    kc wait --for=condition=complete job/engineering-agents-migrate-1-0-0 -n engineering-agents --timeout=300s
  fi
  kc rollout restart deployment -n engineering-agents >/dev/null
  kc rollout status deployment/engineering-agents-api deployment/engineering-agents-worker deployment/engineering-agents-sandbox-worker -n engineering-agents --timeout=300s
  kc get pods -n engineering-agents-deps && kc get pods -n engineering-agents
  echo "API: kubectl --context $CTX port-forward -n engineering-agents svc/engineering-agents-api 8000:80  (keys: overlays/local)"
}

bench() {
  # scripts/kind_local.sh bench                  the whole development suite
  # scripts/kind_local.sh bench <task-id>...     only these tasks
  local job ids=""
  for id in "$@"; do ids+="\"--id\", \"$id\", "; done
  if [ -n "$ids" ]; then
    job="$(sed "s/\"--suite\", \"dev\", /\"--suite\", \"all\", $ids/" "$ROOT/infra/kubernetes/jobs/benchmark.yaml" | kc create -f - -o name)"
  else
    job="$(kc create -f "$ROOT/infra/kubernetes/jobs/benchmark.yaml" -o name)"
  fi
  echo "$job"
  kc wait -n engineering-agents --for=condition=complete "$job" --timeout=3600s || true
  kc logs -n engineering-agents "$job" | grep -E "PASS|FAIL|task_success_rate|Error"
}

case "${1:-}" in
  up) up ;;
  bench) shift; bench "$@" ;;
  down) "$KIND" delete cluster --name "$CLUSTER" ;;
  *) echo "usage: $0 up|bench|down" >&2; exit 2 ;;
esac
