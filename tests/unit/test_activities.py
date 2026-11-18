"""Activities are idempotent: a retried model step or tool call returns the stored result instead of running again."""

from __future__ import annotations

from pathlib import Path

from engineering_agents.config import Settings
from engineering_agents.engine.activities import Activities
from engineering_agents.engine.protocol import LLMStepInput, ScopeModel, ToolCallInput, TranscriptStart
from engineering_agents.engine.runtime import AuditLog, Runtime
from engineering_agents.llm.fake import ScriptedProvider, respond
from engineering_agents.llm.types import Message, ToolCall
from engineering_agents.repo.store import WorkspaceManager
from engineering_agents.store.files import FileArtifactStore, FileTranscriptStore, MemoryEventSink


def runtime(tmp_path: Path, store, provider) -> Runtime:  # type: ignore[no-untyped-def]
    return Runtime(
        settings=Settings(data_dir=tmp_path / "data"),
        store=store,
        workspaces=WorkspaceManager(store, tmp_path / "ws"),
        sandbox=None,
        provider=provider,
        transcripts=FileTranscriptStore(tmp_path / "transcripts"),
        artifacts=FileArtifactStore(tmp_path / "art"),
        events=MemoryEventSink(),
        audit=AuditLog(None),
    )


async def test_llm_step_is_not_repeated(tmp_path: Path, make_repo) -> None:
    store, _ = make_repo()
    provider = ScriptedProvider({"reviewer": [respond("", [("read_file", {"path": "README.md"})])]})
    acts = Activities(runtime(tmp_path, store, provider))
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
    first = await acts.llm_step(step)
    again = await acts.llm_step(step)  # e.g. the worker died before reporting the first result
    assert len(provider.calls) == 1
    assert again.reused and again.tool_calls == first.tool_calls
    assert again.usage.llm_calls == 1


async def test_tool_call_is_not_repeated(tmp_path: Path, make_repo) -> None:
    store, base = make_repo()
    acts = Activities(runtime(tmp_path, store, ScriptedProvider()))
    call = ToolCallInput(
        task_id="t",
        node_id="n",
        agent="implementation",
        transcript_id="t/n",
        seq=2,
        step=1,
        call=ToolCall(id="c1", name="create_file", arguments={"path": "app/new.py", "content": "x=1\n"}),
        repo="sample",
        profile="sample",
        base_sha=base,
        tree=base,
        scope=ScopeModel(files=[], dirs=["app"]),
    )
    first = await acts.tool_call(call)
    assert first.ok and first.tree_out != base
    again = await acts.tool_call(call)
    assert again.reused and again.tree_out == first.tree_out
    transcript = acts.rt.transcripts.load("t/n")
    assert transcript[-1].role == "tool" and transcript[-1].tool_call_id == "c1"


async def test_unknown_tool_and_bad_arguments(tmp_path: Path, make_repo) -> None:
    store, base = make_repo()
    acts = Activities(runtime(tmp_path, store, ScriptedProvider()))
    unknown = ToolCallInput(
        task_id="t",
        node_id="n",
        agent="reviewer",
        transcript_id="t/n",
        seq=1,
        step=1,
        call=ToolCall(id="c", name="bash", arguments={"cmd": "rm -rf /"}),
        repo="sample",
        profile="sample",
        base_sha=base,
        tree=base,
    )
    out = await acts.tool_call(unknown)
    assert not out.ok and "unknown tool" in out.content
    broken = unknown.model_copy(update={"seq": 2, "call": ToolCall(id="d", name="read_file", parse_error="bad JSON")})
    assert "bad JSON" in (await acts.tool_call(broken)).content


async def test_merge_and_deliver(tmp_path: Path, make_repo) -> None:
    from engineering_agents.engine.messages import DeliverIn, MergeIn

    store, base = make_repo()
    acts = Activities(runtime(tmp_path, store, ScriptedProvider()))
    ws = acts.rt.workspaces.get("t", "sample", "a")
    ws.sync(base)
    (ws.path / "app" / "pricing.py").write_text("# a\n", encoding="utf-8")
    left = ws.checkpoint(base, "a", author="x")
    ws2 = acts.rt.workspaces.get("t", "sample", "b")
    ws2.sync(base)
    (ws2.path / "tests" / "test_new.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
    right = ws2.checkpoint(base, "b", author="x")
    merged = await acts.merge_lanes(MergeIn(task_id="t", repo="sample", base=base, lanes=[("a", left), ("b", right)]))
    assert merged.ok
    files = {c.path for c in store.changed_files("sample", base, merged.head)}
    assert files == {"app/pricing.py", "tests/test_new.py"}
    out = await acts.deliver(
        DeliverIn(task_id="t", repo="sample", base_sha=base, head=merged.head, title="T", body="B")
    )
    assert out.delivery.branch == "engineering-agents/t"
    assert store.resolve("sample", "engineering-agents/t") == out.delivery.commit
    assert store.git("sample").run("rev-list", "--count", f"{base}..engineering-agents/t").strip() == "1"  # squashed


async def test_forced_finish_offers_only_finish_with_its_schema(tmp_path: Path, make_repo) -> None:
    store, _ = make_repo()
    provider = ScriptedProvider({"reviewer": [respond("", [("finish", {"verdict": "approve"})])]})
    acts = Activities(runtime(tmp_path, store, provider))
    await acts.transcript_start(TranscriptStart(transcript_id="t/n", messages=[Message(role="user", content="go")]))
    schema = {"type": "object", "properties": {"verdict": {"type": "string"}}, "required": ["verdict"]}
    out = await acts.llm_step(
        LLMStepInput(
            task_id="t",
            node_id="n",
            agent="reviewer",
            transcript_id="t/n",
            seq=1,
            tools=["read_file", "search_code"],
            finish_schema=schema,
            finish_description="done",
            force_finish=True,
        )
    )
    request = provider.calls[0]
    assert [t.name for t in request.tools] == ["finish"] and request.response_schema == schema
    assert out.tool_calls[0].name == "finish"


async def test_model_errors_are_retried_for_about_a_minute(tmp_path: Path, make_repo, monkeypatch) -> None:
    # a dropped SSH tunnel to the GPU must not fail the node: the tunnel reconnects within seconds
    import engineering_agents.engine.activities as activities
    from engineering_agents.llm.types import LLMError, LLMRequest, LLMResponse, Provider

    delays: list[float] = []

    async def no_wait(seconds: float) -> None:
        delays.append(seconds)

    monkeypatch.setattr(activities.asyncio, "sleep", no_wait)

    class Flaky(Provider):
        name = "flaky"

        def __init__(self, failures: int) -> None:
            self.failures = failures

        async def complete(self, request: LLMRequest) -> LLMResponse:
            if self.failures:
                self.failures -= 1
                raise LLMError("connection refused", retryable=True)
            return respond("", [("finish", {"verdict": "approve"})])

    store, _ = make_repo()

    async def step(provider: Provider, seq: int):  # type: ignore[no-untyped-def]
        acts = Activities(runtime(tmp_path / str(seq), store, provider))
        await acts.transcript_start(TranscriptStart(transcript_id="t/n", messages=[Message(role="user", content="go")]))
        return await acts.llm_step(
            LLMStepInput(
                task_id="t",
                node_id="n",
                agent="reviewer",
                transcript_id="t/n",
                seq=1,
                tools=[],
                finish_schema={"type": "object"},
                finish_description="done",
            )
        )

    out = await step(Flaky(5), 1)
    assert out.tool_calls[0].name == "finish" and delays == [2, 4, 8, 16, 30]
    delays.clear()
    try:
        await step(Flaky(6), 2)
    except LLMError:
        pass
    else:
        raise AssertionError("six failures in a row must surface")
    assert sum(delays) == 60
