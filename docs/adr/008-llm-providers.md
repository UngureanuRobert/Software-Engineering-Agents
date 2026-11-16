# ADR-008: Configurable model providers; open models on a rented GPU

**Status:** accepted

## Decision
`Provider.complete(LLMRequest) -> LLMResponse` with:
- `openai_compat`: any OpenAI-compatible endpoint — Ollama or vLLM serving an open model, typically on a RunPod GPU
  reached through an SSH tunnel. Native tool calls or a JSON tool protocol for models without them; argument
  normalisation for the usual open-model mistakes; `reasoning_effort` passthrough; cost from GPU price × time;
- `fake`: scripted responses for tests and the demo; cassettes record real runs and replay them.

Two roles: `strong` (planner, implementation, tests, review, security) and `fast` (intake, analysis, failure
triage), each configurable. Every call is audited (`llm_calls`) and counted against the task budget.

## Consequences
- The benchmark compares orchestration modes and models on the same tasks. Benchmark runs with open models use the
  self-hosted endpoint; see `docs/RUNBOOK.md`.
