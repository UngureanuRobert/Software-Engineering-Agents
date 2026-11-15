"""Cost of an LLM call: list prices for hosted models, GPU time for self-hosted ones."""

from __future__ import annotations

from engineering_agents.llm.types import LLMUsage

# USD per million tokens for a hosted model priced per token: input, output, cache read, cache write.
# Empty by default: the benchmark runs self-hosted models, whose cost is GPU time (gpu_cost below).
PRICES: dict[str, tuple[float, float, float, float]] = {}


def token_cost(model: str, usage: LLMUsage) -> float:
    prices = PRICES.get(model)
    if prices is None:
        return 0.0
    inp, out, read, write = prices
    return round(
        (
            usage.input_tokens * inp
            + usage.output_tokens * out
            + usage.cache_read_tokens * read
            + usage.cache_write_tokens * write
        )
        / 1_000_000,
        6,
    )


def gpu_cost(latency_s: float, gpu_cost_per_hour: float) -> float:
    """Self-hosted models (Ollama / vLLM on a rented GPU): the GPU time the call occupied."""
    return round(latency_s * gpu_cost_per_hour / 3600, 6)
