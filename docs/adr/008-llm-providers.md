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

Added after the first GPU runs (2026-11-18), from what the development tasks showed:
- `LLMRequest.response_schema`: a final answer constrained to the `finish` schema. `openai_compat` sends it as
  `response_format` with the JSON schema, which Ollama and vLLM enforce while the model writes (verified on Ollama
  0.40.16 with the agents' nested schemas); every property is made required in the constrained schema (a 3B model
  otherwise answered a forced plan without subtasks); a server that rejects the option gets the schema in the prompt.
  The agent loop uses it on an agent's last step and after two
  rejected `finish` calls: a local model had sent a list of objects as Markdown text in every `finish` until its step limit.
- `ENGINEERING_AGENTS_LLM_MAX_CONCURRENCY`: at most N calls in flight per process, equal to the server's parallel slots. Twelve
  agents on six Ollama slots made the median call 5–10× slower (3 s alone, 17–37 s oversubscribed).

## Consequences
- The benchmark compares orchestration modes and models on the same tasks. Benchmark runs with open models use the
  self-hosted endpoint; see `docs/RUNBOOK.md`.
