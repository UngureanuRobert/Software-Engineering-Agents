"""Model calls, tool calls, sandbox runs and finished tasks produce spans and Prometheus samples; JSON logs carry the
trace id of the span they were written in."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client import REGISTRY

from engineering_agents.engine.activities import Activities
from engineering_agents.engine.messages import EventsIn
from engineering_agents.engine.protocol import LLMStepInput, ScopeModel, ToolCallInput, TranscriptStart
from engineering_agents.llm.fake import ScriptedProvider, respond
from engineering_agents.llm.types import Message, ToolCall
from engineering_agents.observability.sandbox import InstrumentedSandbox
from engineering_agents.observability.setup import JsonFormatter, tracer
from engineering_agents.sandbox.base import SandboxBackend, SandboxRequest, SandboxResult
from tests.unit.test_activities import runtime

EXPORTER = InMemorySpanExporter()


@pytest.fixture(scope="module", autouse=True)
def tracing() -> None:
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(EXPORTER))
    trace.set_tracer_provider(provider)


def sample(name: str, labels: dict[str, str]) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


async def test_model_and_tool_calls_are_traced_and_counted(tmp_path: Path, make_repo) -> None:
    EXPORTER.clear()
    store, base = make_repo()
    provider = ScriptedProvider({"reviewer": [respond("", [("read_file", {"path": "README.md"})])]})
    acts = Activities(runtime(tmp_path, store, provider))
    labels = {"provider": "fake", "model": "fake", "agent": "reviewer", "outcome": "ok"}
    before = sample("engineering_agents_llm_calls_total", labels)
    tool_labels = {"agent": "reviewer", "tool": "read_file", "result": "ok"}
    tools_before = sample("engineering_agents_tool_calls_total", tool_labels)

    await acts.transcript_start(TranscriptStart(transcript_id="t/n", messages=[Message(role="user", content="go")]))
    step = LLMStepInput(
        task_id="t",
        node_id="n",
        agent="reviewer",
        transcript_id="t/n",
        seq=1,
        tools=["read_file"],
        finish_schema={"type": "object"},
        finish_description="done",
    )
    await acts.llm_step(step)
    await acts.tool_call(
        ToolCallInput(
            task_id="t",
            node_id="n",
            agent="reviewer",
            transcript_id="t/n",
            seq=2,
            call=ToolCall(id="c1", name="read_file", arguments={"path": "README.md"}),
            repo="sample",
            profile="sample",
            base_sha=base,
            tree=base,
            step=1,
            scope=ScopeModel(read_only=True),
        )
    )
    assert sample("engineering_agents_llm_calls_total", labels) == before + 1
    assert (
        sample("engineering_agents_llm_tokens_total", {"provider": "fake", "model": "fake", "direction": "output"})
        >= 20
    )
    assert sample("engineering_agents_tool_calls_total", tool_labels) == tools_before + 1

    spans = {s.name: s for s in EXPORTER.get_finished_spans()}
    chat = spans["chat reviewer"]
    assert chat.attributes["gen_ai.system"] == "fake"
    assert chat.attributes["gen_ai.usage.output_tokens"] == 20
    assert chat.attributes["engineering_agents.task_id"] == "t"
    assert "tool read_file" in spans


class Fake(SandboxBackend):
    name = "fake"

    async def run(self, request: SandboxRequest) -> SandboxResult:
        return SandboxResult(exit_code=1, stdout="", stderr="", duration_s=0.5, timed_out=request.label == "slow")


async def test_sandbox_runs_are_measured() -> None:
    sandbox = InstrumentedSandbox(Fake())
    before = sample("engineering_agents_sandbox_runs_total", {"profile": "p", "result": "timeout"})
    await sandbox.run(SandboxRequest(profile="p", argv=["pytest"], archive=b"", label="slow"))
    await sandbox.run(SandboxRequest(profile="p", argv=["pytest"], archive=b"", label="fast"))
    assert sample("engineering_agents_sandbox_runs_total", {"profile": "p", "result": "timeout"}) == before + 1
    assert sample("engineering_agents_sandbox_runs_total", {"profile": "p", "result": "nonzero"}) >= 1
    assert sample("engineering_agents_sandbox_run_seconds_count", {"profile": "p"}) >= 2
    assert sandbox.name == "fake"


async def test_finished_tasks_are_counted(tmp_path: Path, make_repo) -> None:
    store, _ = make_repo()
    acts = Activities(runtime(tmp_path, store, ScriptedProvider()))
    labels = {"outcome": "delivered", "mode": "graph"}
    before = sample("engineering_agents_tasks_finished_total", labels)
    event = {"seq": 9, "ts": "2026-11-16T10:00:00+00:00", "type": "task_finished", "actor": "supervisor"}
    await acts.record_events(
        EventsIn(
            task_id="t", events=[{**event, "payload": {"outcome": "delivered"}}], state={"spec": {"mode": "graph"}}
        )
    )
    assert sample("engineering_agents_tasks_finished_total", labels) == before + 1


def test_json_logs_carry_the_trace_id() -> None:
    record = logging.LogRecord("engineering-agents", logging.INFO, __file__, 1, "hello %s", ("world",), None)
    with tracer.start_as_current_span("work") as span:
        line = json.loads(JsonFormatter().format(record))
    assert line["message"] == "hello world"
    assert line["trace_id"] == f"{span.get_span_context().trace_id:032x}"
