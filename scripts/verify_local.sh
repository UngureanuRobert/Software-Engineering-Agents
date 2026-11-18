#!/usr/bin/env bash
# shellcheck disable=SC2317  # the check functions are called indirectly, through step()
# Every check of the project, run locally. Software Engineering Agents has no remote: this script is its CI
# (.github/workflows/ci.yml describes the same steps for whoever hosts a copy of the repository).
#
#   bash scripts/verify_local.sh            everything (about an hour: the benchmarks run in the Docker sandbox)
#   bash scripts/verify_local.sh --quick    code, tests and infrastructure checks, no benchmarks
#   bash scripts/verify_local.sh --k8s      everything, plus three tasks through a local Kubernetes cluster
#                                           (kind + Calico; KIND=/path/to/kind if kind is not on PATH)
#
# Needs: uv, docker (running), npm, kubectl. Logs: .agents/verify/<step>.log
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 2
HOST_DIR="$(pwd -W 2>/dev/null || pwd)"   # Docker Desktop on Windows wants a Windows path for bind mounts
OUT="$ROOT/.agents/verify"
mkdir -p "$OUT"
QUICK=0
K8S=0
for arg in "$@"; do
  case "$arg" in
    --quick) QUICK=1 ;;
    --k8s) K8S=1 ;;
    *) echo "usage: $0 [--quick] [--k8s]" >&2; exit 2 ;;
  esac
done

results=()
failed=0
step() {
  local name="$1" start=$SECONDS
  shift
  printf '%-22s ' "$name"
  if "$@" >"$OUT/$name.log" 2>&1; then
    results+=("PASS  $name ($((SECONDS - start))s)")
    echo "ok"
  else
    results+=("FAIL  $name ($((SECONDS - start))s)  -> .agents/verify/$name.log")
    failed=1
    echo "FAILED"
  fi
}
in_docker() { MSYS_NO_PATHCONV=1 docker run --rm "$@"; }
TRIVY=aquasec/trivy:0.58.1
TERRAFORM=hashicorp/terraform:1.9.8

lint() { uv run ruff check src tests scripts && uv run ruff format --check src tests scripts; }
types() { uv run mypy; }
database() { docker compose up -d --wait engineering-agents-db; }
tests() { uv run pytest tests/unit tests/integration tests/e2e -m "not docker" -q -rs; }
sandbox_images() { uv run engineering-agents sandbox build; }
sandbox_isolation() { uv run pytest tests/sandbox -q; }
harness() { uv run engineering-agents bench validate --backend docker --concurrency 4; }
oracle() { uv run engineering-agents bench run --mode oracle --suite dev --backend docker --concurrency 4 --label verify --output "$OUT/oracle.json"; }
noop() { uv run engineering-agents bench run --mode noop --suite dev --backend docker --concurrency 4 --label verify --output "$OUT/noop.json"; }
review() { uv run engineering-agents bench review --judges deterministic --backend docker --concurrency 4 --label verify --output "$OUT/review.json"; }
gate() { uv run python scripts/ci_gate.py --oracle "$OUT/oracle.json" --noop "$OUT/noop.json" --review "$OUT/review.json"; }
dashboard() { (cd dashboard && npm ci --no-audit --no-fund && npm run build); }
images() { docker compose build engineering-agents-worker engineering-agents-api; }
image_scan() {
  local image rc=0
  for image in engineering-agents/worker:1.0.0 engineering-agents/control:1.0.0 engineering-agents-sandbox-shopapi:latest engineering-agents-sandbox-ledgerlib:latest; do
    in_docker -v //var/run/docker.sock:/var/run/docker.sock -v engineering-agents-trivy-cache:/root/.cache "$TRIVY" image \
      --quiet --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 "$image" || rc=1
  done
  return "$rc"
}
config_scan() {
  in_docker -v "$HOST_DIR:/repo:ro" -v engineering-agents-trivy-cache:/root/.cache -w /repo "$TRIVY" config --quiet \
    --exit-code 1 --severity MEDIUM,HIGH,CRITICAL --ignorefile .trivyignore.yaml \
    --skip-dirs targets --skip-dirs dashboard/node_modules --skip-dirs .venv --skip-dirs infra/terraform/.terraform \
    --skip-dirs .agents --skip-dirs .git --timeout 15m .  # .agents: run data (repos, workspaces), not source
}
terraform() {
  local tf=(-v "$HOST_DIR/infra/terraform:/tf" -w /tf "$TERRAFORM")
  in_docker "${tf[@]}" fmt -check -recursive && in_docker "${tf[@]}" init -backend=false -input=false &&
    in_docker "${tf[@]}" validate && in_docker "${tf[@]}" test
}
kubernetes_render() {
  kubectl kustomize infra/kubernetes/base >/dev/null && kubectl kustomize infra/kubernetes/overlays/azure >/dev/null &&
    kubectl kustomize infra/kubernetes/overlays/local >/dev/null
}
compose_config() { ENGINEERING_AGENTS_DB_PASSWORD=verify docker compose config -q; }
scripts_lint() {
  in_docker -v "$HOST_DIR:/repo" -w /repo rhysd/actionlint:1.7.4 -no-color &&
    in_docker -v "$HOST_DIR:/mnt" koalaman/shellcheck:v0.10.0 /mnt/scripts/kind_local.sh /mnt/scripts/verify_local.sh /mnt/scripts/gpu_bench.sh /mnt/scripts/tunnel.sh
}
kubernetes() {
  bash scripts/kind_local.sh up &&
    bash scripts/kind_local.sh bench ledger-ledgerfmt-upgrade shopapi-loyalty-discount shopapi-health-details |
    tee "$OUT/kubernetes-bench.log" && grep -q '"task_success_rate": 100.0' "$OUT/kubernetes-bench.log"
}

step lint lint
step types types
step database database
step tests tests
step sandbox-images sandbox_images
step sandbox-isolation sandbox_isolation
if [ "$QUICK" -eq 0 ]; then
  step harness harness
  step oracle oracle
  step noop noop
  step review review
  step gate gate
fi
step dashboard dashboard
step images images
step image-scan image_scan
step config-scan config_scan
step terraform terraform
step kubernetes-render kubernetes_render
step compose-config compose_config
step scripts-lint scripts_lint
if [ "$K8S" -eq 1 ]; then
  step kubernetes kubernetes
fi

echo
printf '%s\n' "${results[@]}"
exit $failed
