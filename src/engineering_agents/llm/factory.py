from __future__ import annotations

from engineering_agents.config import Settings
from engineering_agents.llm.cassette import RecordingProvider, ReplayProvider
from engineering_agents.llm.types import Provider


def make_provider(settings: Settings) -> Provider:
    if settings.cassette_mode == "replay":
        return ReplayProvider(settings.cassette_dir)
    provider: Provider
    if settings.llm_provider == "openai_compat":
        from engineering_agents.llm.openai_provider import OpenAICompatProvider

        provider = OpenAICompatProvider(
            base_url=settings.openai_base_url,
            api_key=settings.openai_api_key,
            model_strong=settings.model_strong,
            model_fast=settings.model_fast,
            tool_mode=settings.openai_tool_mode,
            reasoning_effort=settings.openai_reasoning_effort,
            temperature=settings.llm_temperature,
            timeout_s=settings.llm_timeout_s,
            gpu_cost_per_hour=settings.gpu_cost_per_hour,
        )
    else:
        from engineering_agents.llm.fake import ScriptedProvider

        provider = ScriptedProvider()
    if settings.cassette_mode == "record":
        provider = RecordingProvider(provider, settings.cassette_dir)
    if settings.llm_max_concurrency > 0:
        from engineering_agents.llm.limit import LimitedProvider

        provider = LimitedProvider(provider, settings.llm_max_concurrency)
    return provider
