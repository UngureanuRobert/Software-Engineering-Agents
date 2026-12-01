"""Prometheus metrics shared by the API and the workers (one registry per process)."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

API_REQUESTS = Counter("engineering_agents_api_requests_total", "API requests", ["method", "route", "status"])
API_LATENCY = Histogram(
    "engineering_agents_api_request_seconds",
    "API request latency",
    ["route"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)
TASKS_STARTED = Counter("engineering_agents_tasks_started_total", "Tasks started", ["mode", "engine"])
TASKS_FINISHED = Counter("engineering_agents_tasks_finished_total", "Tasks finished", ["outcome", "mode"])
TASKS_ACTIVE = Gauge("engineering_agents_tasks_active", "Tasks running in this process (local engine)")
APPROVALS = Counter("engineering_agents_approvals_decided_total", "Approval decisions", ["kind", "decision"])

LLM_CALLS = Counter("engineering_agents_llm_calls_total", "Model calls", ["provider", "model", "agent", "outcome"])
LLM_TOKENS = Counter("engineering_agents_llm_tokens_total", "Model tokens", ["provider", "model", "direction"])
LLM_COST = Counter(
    "engineering_agents_llm_cost_usd_total", "Model cost (USD; GPU time for self-hosted models)", ["model"]
)
LLM_LATENCY = Histogram(
    "engineering_agents_llm_call_seconds",
    "Model call latency",
    ["provider", "model"],
    buckets=(0.5, 1, 2, 5, 10, 20, 40, 80, 160),
)
TOOL_CALLS = Counter("engineering_agents_tool_calls_total", "Tool calls", ["agent", "tool", "result"])
SANDBOX_RUNS = Counter("engineering_agents_sandbox_runs_total", "Sandbox executions", ["profile", "result"])
SANDBOX_SECONDS = Histogram(
    "engineering_agents_sandbox_run_seconds",
    "Sandbox execution time",
    ["profile"],
    buckets=(0.5, 1, 2, 5, 10, 20, 40, 80, 160, 300),
)
VALIDATIONS = Counter("engineering_agents_validations_total", "Validation pipeline runs", ["level", "passed"])

# Series that exist from process start at 0, so the first event is visible to rate()/increase() (a counter series
# that appears already at 1 loses its first increment).
for _outcome in ("delivered", "needs_clarification", "escalated", "rejected", "failed", "cancelled"):
    for _mode in ("graph", "linear", "single", "oracle", "noop"):
        TASKS_FINISHED.labels(_outcome, _mode)
for _level in ("baseline", "fast", "full"):
    for _passed in ("true", "false"):
        VALIDATIONS.labels(_level, _passed)
