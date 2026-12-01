"""One test per defect found by the full code audit before the second GPU run."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from openai import AsyncOpenAI

from engineering_agents.agents.context import fit_context
from engineering_agents.agents.loop import AgentRun, run_agent
from engineering_agents.analysis.diffcheck import (
    approval_digests,
    check_change,
    find_test_config_tampering,
    find_test_tampering,
)
from engineering_agents.analysis.junit import parse_junit
from engineering_agents.domain.models import (
    Delivery,
    Failure,
    FailureClass,
    Intake,
    Mode,
    NodeKind,
    NodeResult,
    NodeStatus,
    Outcome,
    Plan,
    ReviewVerdict,
    Subtask,
    TaskSpecInput,
    TaskState,
    Usage,
    ValidationReport,
)
from engineering_agents.engine.protocol import LLMStepInput, LLMStepOutput, Signals, ToolCallInput, ToolCallOutput
from engineering_agents.engine.temporal.workflows import TemporalExecutor
from engineering_agents.evals.runner import BenchConfig, BenchRun, evaluate, infrastructure_error, run_benchmark
from engineering_agents.evals.scoring import TaskResult
from engineering_agents.evals.tasks import load_tasks
from engineering_agents.llm.limit import LimitedProvider
from engineering_agents.llm.openai_provider import OpenAICompatProvider, calls_from_text, parse_arguments, require_all
from engineering_agents.llm.types import LLMError, LLMRequest, LLMResponse, Message, Provider, ToolCall, ToolSchema
from engineering_agents.orchestrator import supervisor as sv
from engineering_agents.orchestrator.planning import in_dependency_order
from engineering_agents.sandbox.base import SandboxResult
from engineering_agents.store.postgres import clean
from engineering_agents.tools import impl
from engineering_agents.tools.base import REGISTRY, PolicyDenied, Scope, ToolContext, canonical_path, invoke
from engineering_agents.tools.policy import SANDBOX_TOOLS
from engineering_agents.validation.pipeline import fail_to_pass_ids

NOW = datetime(2026, 11, 23, 12, tzinfo=UTC)


@pytest.fixture
def ctx(make_repo, workspaces):
    files = {
        "app/__init__.py": "",
        "app/pricing.py": 'PATTERN = r"\\d+"\n\n\ndef tax(amount):\n    return amount\n',
        "tests/test_pricing.py": "from app.pricing import tax\n\n\ndef test_tax():\n    assert tax(1) == 1\n",
        ".gitignore": "*.log\n",
        "requirements.txt": "fastapi==0.163.1\n",
        "pyproject.toml": (
            '[project]\nname = "x"\ndependencies = ["fastapi>=0.1", "ledgerfmt>=1.4,<2"]\n'
            '[tool.ruff.lint.isort]\nknown-first-party = ["ledgerfmt"]\n'
        ),
    }
    store, base = make_repo(files)
    manager = workspaces(store)

    def _make(agent: str = "implementation", scope: Scope | None = None) -> ToolContext:
        return ToolContext(
            task_id="t",
            node_id=f"n-{agent}",
            agent=agent,
            repo="sample",
            profile="sample",
            base_sha=base,
            tree=base,
            step=1,
            store=store,
            workspace=manager.get("t", "sample", f"n-{agent}"),
            sandbox=None,
            scope=scope or Scope(files=["app/pricing.py"], dirs=["app"]),
            wheelhouse={"fast": ["1.0.0"], "ledgerfmt": ["2.0.0"]},
        )

    return _make


async def call(ctx: ToolContext, tool: str, **args: Any):
    return await invoke(REGISTRY[tool], ctx, args)


# ---- paths and patches -----------------------------------------------------------------------------------------------


def test_canonical_paths() -> None:
    assert canonical_path("./.github//workflows/./ci.yml") == ".github/workflows/ci.yml"
    assert canonical_path(".\\tests\\test_a.py") == "tests/test_a.py"
    for bad in ("../x", "a/../../x", "/etc/passwd", "C:/x"):
        with pytest.raises(PolicyDenied):
            canonical_path(bad)


@pytest.mark.parametrize(
    "spelling", ["./.github/workflows/x.yml", ".github//workflows/x.yml", ".\\.github\\workflows\\x.yml"]
)
async def test_protected_paths_cannot_be_respelled(ctx, spelling: str) -> None:
    out = await call(ctx("engineer", Scope(unrestricted=True)), "create_file", path=spelling, content="x")
    assert out.denied and "protected" in out.content


@pytest.mark.parametrize("spelling", ["tests//test_pricing.py", "tests/./test_pricing.py", "./tests/test_pricing.py"])
async def test_base_tests_cannot_be_deleted_with_another_spelling(ctx, spelling: str) -> None:
    c = ctx("engineer", Scope(unrestricted=True))
    impl._sync(c)
    out = await call(c, "delete_file", path=spelling)
    assert out.denied and "existing test" in out.content
    assert (c.workspace.path / "tests" / "test_pricing.py").exists()


async def test_a_patch_is_checked_on_what_it_really_did(ctx) -> None:
    c = ctx("engineer", Scope(unrestricted=True))
    rename = (
        "diff --git a/tests/test_pricing.py b/old/pricing.txt\nsimilarity index 100%\n"
        "rename from tests/test_pricing.py\nrename to old/pricing.txt\n"
    )
    out = await call(c, "apply_patch", patch=rename)
    assert out.denied and "existing test" in out.content
    assert (c.workspace.path / "tests" / "test_pricing.py").exists()  # nothing of a refused patch stays
    assert not (c.workspace.path / "old").exists()
    # git strips one leading component whatever it is called
    disguised = "--- /dev/null\n+++ x/.github/workflows/y.yml\n@@ -0,0 +1 @@\n+on: push\n"
    assert (await call(c, "apply_patch", patch=disguised)).denied
    assert not (c.workspace.path / ".github").exists()


async def test_a_patch_cannot_create_a_symlink(ctx) -> None:
    patch = (
        "diff --git a/app/link b/app/link\nnew file mode 120000\n--- /dev/null\n+++ b/app/link\n"
        "@@ -0,0 +1 @@\n+/etc/passwd\n\\ No newline at end of file\n"
    )
    out = await call(ctx(), "apply_patch", patch=patch)
    assert out.denied and "symbolic" in out.content


def _symlink_or_skip(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link)
    except OSError:
        pytest.skip("symbolic links are not available here")


async def test_no_write_through_a_symlink(ctx) -> None:
    c = ctx()
    root = impl._sync(c)
    _symlink_or_skip(root / "app" / "link", root / "tests")
    with pytest.raises(Exception, match="symbolic link"):
        c.workspace.resolve_path("app/link/test_pricing.py", for_write=True)


def test_the_index_does_not_follow_symlinks(tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_text("host secret", encoding="utf-8")
    root = tmp_path / "repo"
    root.mkdir()
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    _symlink_or_skip(root / "b.py", tmp_path / "secret.txt")
    assert set(impl._files(root)) == {"a.py"}


# ---- tools --------------------------------------------------------------------------------------------------------


async def test_search_keeps_backslashes_in_code(ctx) -> None:
    out = await call(ctx("repo_analysis"), "search_code", pattern="PATTERN")
    assert out.ok and 'r"\\d+"' in out.content and out.content.startswith("app/pricing.py:1:")


async def test_an_invalid_search_is_reported(ctx) -> None:
    out = await call(ctx("repo_analysis"), "search_code", pattern="(", regex=True)
    assert not out.ok and out.error == "invalid_search"


async def test_search_keeps_indentation_and_understands_directory_globs(ctx) -> None:
    c = ctx("repo_analysis")
    out = await call(c, "search_code", pattern="return amount", glob="app/**")
    assert out.ok and "app/pricing.py:5:    return amount" in out.content
    assert (await call(c, "search_code", pattern="return amount", glob="tests/**")).content == "no matches"


async def test_a_pathological_regex_cannot_freeze_the_worker(ctx, monkeypatch) -> None:
    monkeypatch.setattr(impl.shutil, "which", lambda _name: None)  # the fallback that runs Python's regex engine
    monkeypatch.setattr(impl, "SEARCH_TIMEOUT_S", 2)
    c = ctx("repo_analysis")
    root = impl._sync(c)
    (root / "app" / "big.py").write_text("x = '" + "a" * 40 + "!'" + chr(10), encoding="utf-8")
    c.tree = c.workspace.checkpoint(c.tree, "big", author="test")
    ticks = 0

    async def heartbeat() -> None:
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.05)

    beat = asyncio.create_task(heartbeat())
    out = await call(c, "search_code", pattern="(a+)+$", regex=True)
    beat.cancel()
    assert not out.ok and out.error == "search_timeout" and ticks > 10  # the event loop kept running


def test_closest_region_is_bounded() -> None:
    text = "\n".join("x" * 100_000 if i % 2 else f"line {i}" for i in range(3_000))
    assert "line" in impl.closest_region(text, "line 1000000")
    assert impl.closest_region("a = 1\n", "") == ""


async def test_an_edit_keeps_crlf_line_endings(ctx) -> None:
    c = ctx()
    root = impl._sync(c)
    (root / "app" / "pricing.py").write_bytes(b"a = 1\r\nb = 2\r\nc = 3\r\n")
    c.tree = c.workspace.checkpoint(c.tree, "crlf", author="test")
    out = await call(c, "replace_in_file", path="app/pricing.py", old="a = 1\nb = 2", new="a = 1\nb = 5")
    assert out.ok, out.content
    assert (root / "app" / "pricing.py").read_bytes() == b"a = 1\r\nb = 5\r\nc = 3\r\n"


async def test_a_file_git_ignores_is_not_reported_as_created(ctx) -> None:
    c = ctx()
    out = await call(c, "create_file", path="app/debug.log", content="x")
    assert not out.ok and out.error == "ignored" and not (c.workspace.path / "app" / "debug.log").exists()


async def test_add_dependency_touches_only_that_package_in_the_dependency_list(ctx) -> None:
    c = ctx()
    out = await call(c, "add_dependency", name="fast", version="1.0.0")
    text = (c.store.read_file("sample", out.tree_out, "pyproject.toml") or b"").decode()
    assert '"fastapi>=0.1"' in text and '"fast>=1.0,<2"' in text
    c2 = ctx()
    out2 = await call(c2, "add_dependency", name="ledgerfmt", version="2.0.0")
    text2 = (c2.store.read_file("sample", out2.tree_out, "pyproject.toml") or b"").decode()
    assert '"ledgerfmt>=2.0,<3"' in text2 and 'known-first-party = ["ledgerfmt"]' in text2


class Crashing:
    def __init__(self, **fields: Any) -> None:
        self.fields = {"exit_code": 2, "stdout": "", "stderr": "boom", "duration_s": 0.1, **fields}

    async def run(self, request: Any) -> SandboxResult:
        return SandboxResult(**self.fields)


@pytest.mark.parametrize("tool", ["run_typecheck", "run_lint"])
async def test_a_crashed_checker_is_not_a_clean_result(ctx, tool: str) -> None:
    c = ctx("engineer", Scope(unrestricted=True))
    c.sandbox = Crashing(timed_out=True, exit_code=-9)  # type: ignore[assignment]
    out = await call(c, tool)
    assert not out.ok and out.transient and "did not finish" in out.content


# ---- agent loop ---------------------------------------------------------------------------------------------------


class Executor:
    def __init__(self, steps: list[Any], tools: Any = None) -> None:
        self.steps, self.tools = list(steps), tools
        self.forced: list[bool] = []
        self.ran: list[str] = []
        self.notes: list[str] = []

    async def llm_step(self, inp: LLMStepInput) -> LLMStepOutput:
        self.forced.append(inp.force_finish)
        step = self.steps.pop(0) if self.steps else "nothing"
        usage = Usage(llm_calls=1)
        if isinstance(step, str):
            return LLMStepOutput(text=step, usage=usage)
        calls = [
            ToolCall(id=f"c{inp.seq}-{i}", name=c[0], arguments=c[1], parse_error=c[2] if len(c) > 2 else "")
            for i, c in enumerate(step)
        ]
        return LLMStepOutput(tool_calls=calls, usage=usage)

    async def tool_call(self, inp: ToolCallInput) -> ToolCallOutput:
        self.ran.append(inp.call.name)
        if self.tools:
            return self.tools(inp)
        return ToolCallOutput(ok=True, content="done", tree_out=f"{inp.tree}+", changed=True)

    async def call(self, name: str, inp: Any, out: Any) -> Any:
        if name == "transcript_append":
            self.notes.append(inp.message.content)
        return out.model_validate({})

    def now(self) -> datetime:
        return NOW

    async def gather(self, *aws: Any) -> list[Any]:
        return list(await asyncio.gather(*aws))

    async def wait(self, condition: Any, timeout_s: float) -> bool:
        return condition()

    @property
    def signals(self) -> Signals:
        return Signals()


def agent(**overrides: Any) -> AgentRun:
    values: dict[str, Any] = {
        "task_id": "t",
        "node_id": "n",
        "agent": "reviewer",
        "prompt": "go",
        "repo": "r",
        "profile": "r",
        "base_sha": "b",
        "tree": "T0",
    }
    return AgentRun(**{**values, **overrides})


async def test_infrastructure_failures_are_not_remembered() -> None:
    results = iter(
        [
            ToolCallOutput(ok=False, content="sandbox down", transient=True),
            ToolCallOutput(ok=True, content="1 passed"),
        ]
    )
    run_tests = ("run_tests", {"selection": ["tests/a.py"]})
    ex = Executor([[run_tests], [run_tests], [("finish", {"summary": "ok"})]], lambda _: next(results))
    assert (await run_agent(ex, agent(agent="implementation"))).ok
    assert ex.ran == ["run_tests", "run_tests"]


async def test_unreadable_calls_are_not_remembered() -> None:
    broken = ("read_file", {}, "arguments are not valid JSON")
    tools = lambda _: ToolCallOutput(ok=False, content="send valid JSON")  # noqa: E731
    ex = Executor([[broken], [broken], [("finish", {"verdict": "approve"})]], tools)
    assert (await run_agent(ex, agent())).ok
    assert ex.ran == ["read_file", "read_file"]


async def test_failed_forced_answers_stop_spending_model_calls() -> None:
    ex = Executor([[("finish", {"verdict": "maybe"})]] * 30)
    outcome = await run_agent(ex, agent(max_steps=30))
    assert not outcome.ok and "constrained" in outcome.error
    assert ex.forced == [False, False, True, True]


async def test_answers_without_tools_only_count_in_a_row() -> None:
    read = lambda n: [("read_file", {"path": f"{n}.py"})]  # noqa: E731
    steps = ["hm", read(1), "hm", read(2), "hm", read(3), [("finish", {"verdict": "approve"})]]
    ex = Executor(steps, lambda _: ToolCallOutput(ok=True, content="x"))
    assert (await run_agent(ex, agent())).ok


async def test_an_agent_that_stops_talking_to_tools_keeps_its_edits() -> None:
    ex = Executor([[("replace_in_file", {"path": "a.py"})], "done", "really done", "bye", "bye"])
    outcome = await run_agent(ex, agent(agent="implementation"))
    assert outcome.ok and outcome.tree == "T0+" and "stopped calling tools" in outcome.output["summary"]


# ---- providers ------------------------------------------------------------------------------------------------------


def _provider(server: Any) -> OpenAICompatProvider:
    provider = OpenAICompatProvider(base_url="http://ollama.test/v1", model_strong="m")
    provider.client = AsyncOpenAI(
        base_url="http://ollama.test/v1",
        api_key="x",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(server)),
    )
    return provider


def _reply(body: dict[str, Any], content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "x",
            "object": "chat.completion",
            "created": 0,
            "model": body["model"],
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        },
    )


SCHEMA = {"type": "object", "properties": {"summary": {"type": "string"}}}


def _final() -> LLMRequest:
    return LLMRequest(
        system="s",
        messages=[Message(role="user", content="go")],
        tools=[ToolSchema(name="finish", description="d", parameters=SCHEMA)],
        response_schema=SCHEMA,
    )


async def test_an_empty_structured_answer_is_an_error() -> None:
    response = await _provider(lambda r: _reply(json.loads(r.content), "")).complete(_final())
    assert response.tool_calls[0].parse_error


@pytest.mark.parametrize("status", [422, 500])
async def test_a_refused_schema_falls_back_to_the_prompt(status: int) -> None:
    def server(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if "response_format" in body:
            return httpx.Response(status, json={"error": {"message": "cannot compile the grammar"}})
        return _reply(body, '{"summary": "s"}')

    response = await _provider(server).complete(_final())
    assert response.tool_calls[0].arguments == {"summary": "s"}


async def test_an_unreachable_server_is_not_a_refused_schema() -> None:
    calls = []

    def server(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise httpx.ConnectError("refused")

    with pytest.raises(LLMError):
        await _provider(server).complete(_final())
    assert len(calls) == 1


def test_valid_json_is_never_replaced_by_a_fenced_block_inside_it() -> None:
    content = 'Example:\n```json\n{"a": 1}\n```\n'
    raw = json.dumps({"path": "README.md", "content": content})
    assert parse_arguments(raw, []) == ({"path": "README.md", "content": content}, "")
    text = json.dumps({"name": "create_file", "arguments": {"path": "README.md", "content": content}})
    calls, _ = calls_from_text(text, {"create_file"}, [])
    assert calls[0].arguments["path"] == "README.md"


def test_required_fields_follow_the_schema_structure() -> None:
    schema = {
        "type": "object",
        "properties": {"properties": {"type": "string"}, "items": {"type": "array", "items": {"$ref": "#/$defs/I"}}},
        "$defs": {"I": {"type": "object", "properties": {"id": {"type": "string"}}}},
    }
    strict = require_all(schema)
    assert strict["required"] == ["properties", "items"]
    assert "required" not in strict["properties"]  # a field called "properties" is not a schema keyword
    assert strict["$defs"]["I"]["required"] == ["id"]


def test_the_limit_works_across_event_loops() -> None:
    class Slow(Provider):
        name = "slow"

        async def complete(self, request: LLMRequest) -> LLMResponse:
            await asyncio.sleep(0.001)
            return LLMResponse(text="ok")

    limited = LimitedProvider(Slow(), 1)
    request = LLMRequest(system="s", messages=[Message(role="user", content="x")])

    async def burst() -> None:
        await asyncio.gather(*(limited.complete(request) for _ in range(3)))

    for _ in range(5):
        asyncio.run(burst())


# ---- context ------------------------------------------------------------------------------------------------------


def test_old_tool_call_arguments_are_shortened_to_fit() -> None:
    big = "x = 1\n" * 4_000
    messages = [Message(role="user", content="the task")]
    for i in range(8):
        call = ToolCall(id=f"c{i}", name="create_file", arguments={"path": f"f{i}.py", "content": big})
        messages += [
            Message(role="assistant", tool_calls=[call]),
            Message(role="tool", tool_call_id=f"c{i}", name="create_file", content="created"),
        ]
    fitted, shortened = fit_context(messages, 8_000)
    assert shortened and fitted[0].content == "the task"
    assert (
        len(fitted[1].tool_calls[0].arguments["content"]) < 500 and fitted[1].tool_calls[0].arguments["path"] == "f0.py"
    )
    assert fitted[-2].tool_calls[0].arguments["content"] == big  # the recent exchanges stay whole


# ---- supervisor ---------------------------------------------------------------------------------------------------


INTAKE = Intake(summary="s", task_kind="bug_fix", criteria=[{"id": "AC1", "text": "t"}])  # type: ignore[list-item]


def state(mode: Mode = Mode.GRAPH) -> TaskState:
    s = TaskState(spec=TaskSpecInput(task_id="t", repo="r", issue="x" * 50, mode=mode), base_sha="b", head="b")
    s.intake = INTAKE
    return s


def report(ok: bool = True, **fields: Any) -> ValidationReport:
    return ValidationReport(tree="b", kind="fast", ok=ok, **fields)


def test_plans_may_list_dependencies_in_any_order() -> None:
    subs = [
        Subtask(id="S2", goal="g", files=["b.py"]),
        Subtask(id="S1", goal="g", files=["a.py"], depends_on=["S3", "S2"]),
        Subtask(id="S3", goal="g", files=["c.py"]),
        Subtask(id="T1", kind="tests", goal="t"),
    ]
    assert [s.id for s in in_dependency_order(subs[:3])] == ["S2", "S3", "S1"]
    s = state()
    first = sv._build(s, Plan(subtasks=subs))
    assert {n.subtask_id for n in first.nodes} == {"S2", "S3", "T1"}
    s1 = next(n for n in s.nodes if n.subtask_id == "S1")
    assert len(s1.depends_on) == 2  # it waits for both


def test_a_failed_validation_never_reuses_the_previous_verdict() -> None:
    s = state()
    s.validation = report(ok=True)
    s.phase = "validate"
    node = sv._add(s, NodeKind.VALIDATE)
    sv.apply(s, NodeResult(node_id=node.id, ok=False, error="SandboxUnavailable: docker"), NOW)
    assert s.validation is None
    command = sv.decide(s, NOW)
    assert (
        isinstance(command, sv.Finish) and command.outcome == Outcome.FAILED and "SandboxUnavailable" in command.reason
    )


def test_a_failed_security_review_blocks_delivery() -> None:
    s = state()
    s.phase = "review"
    s.validation = report()
    s.review = ReviewVerdict(verdict="approve")
    node = sv._add(s, NodeKind.SECURITY_REVIEW)
    node.status = NodeStatus.FAILED
    node.error = "no finish"
    command = sv._after_review(s)
    assert isinstance(command, sv.Finish) and command.outcome == Outcome.ESCALATED and "security" in command.reason


def test_an_approval_covers_only_the_content_that_was_approved() -> None:
    s = state()
    s.validation = report(approvals_needed=["dependency_change"], approval_digests={"dependency_change": "v1"})
    first = sv._approvals_or_full(s)
    assert isinstance(first, sv.AwaitApproval)
    s.approvals[0].status = "approved"
    assert isinstance(sv._approvals_or_full(s), sv.RunNodes)  # the same content: no new question
    s.phase = "validate"
    s.validation = report(approvals_needed=["dependency_change"], approval_digests={"dependency_change": "v2"})
    again = sv._approvals_or_full(s)
    assert isinstance(again, sv.AwaitApproval) and len(s.approvals) == 2


def test_approval_digests_follow_the_files() -> None:
    a = approval_digests(["requirements.txt"], {}, {"requirements.txt": "x==1\n"})
    b = approval_digests(["requirements.txt"], {}, {"requirements.txt": "x==2\n"})
    assert set(a) == {"dependency_change"} and a != b


def test_a_full_validation_failure_is_what_triage_sees() -> None:
    s = state()
    s.plan = Plan(subtasks=[Subtask(id="S1", goal="g", files=["a.py"])])
    s.validation = report(ok=True)
    failure = Failure(fingerprint="f", stage="suite", nodeid="tests/a.py::t")
    s.full_validation = ValidationReport(tree="b", kind="full", ok=False, failures=[failure])
    s.phase = "full"
    command = sv._advance(s, NOW)
    assert isinstance(command, sv.RunNodes) and command.nodes[0].kind == NodeKind.ANALYZE_FAILURE
    assert s.validation is s.full_validation


# ---- validation ---------------------------------------------------------------------------------------------------


COLLECTION_ERROR = (
    b'<testsuites><testsuite><testcase classname="" name="tests.test_new" file="tests/test_new.py" time="0">'
    b'<error message="collection failure">ImportError</error></testcase></testsuite></testsuites>'
)


def test_a_new_test_importing_what_the_change_adds_fails_on_the_base() -> None:
    new = ["tests/test_new.py::test_a", "tests/test_new.py::test_b"]
    assert fail_to_pass_ids(new, parse_junit(COLLECTION_ERROR)) == new
    other = ["tests/test_other.py::test_c"]
    assert fail_to_pass_ids(other, parse_junit(COLLECTION_ERROR)) == []
    assert fail_to_pass_ids(new, parse_junit(None)) == new


def test_conftest_hooks_that_hide_tests_are_blocked() -> None:
    hook = "def pytest_collection_modifyitems(items):\n    items.clear()\n"
    flags = find_test_config_tampering({}, {"tests/conftest.py": hook})
    assert flags and flags[0].blocking
    fixture = "import pytest\n\n\n@pytest.fixture\ndef client():\n    return 1\n"
    assert find_test_config_tampering({}, {"tests/conftest.py": fixture}) == []
    assert not find_test_config_tampering({"tests/conftest.py": hook}, {"tests/conftest.py": hook + fixture})


def test_pytest_configuration_changes_are_blocked() -> None:
    old = '[project]\nname = "x"\n[tool.pytest.ini_options]\naddopts = "-q"\n'
    new = old.replace('"-q"', '"-q -k nothing"')
    flags = check_change(["pyproject.toml"], {"pyproject.toml": old}, {"pyproject.toml": new})
    assert any(f.kind == "test_config_tampered" and f.blocking for f in flags)
    unrelated = old.replace('name = "x"', 'name = "y"')
    assert not find_test_config_tampering({"pyproject.toml": old}, {"pyproject.toml": unrelated})


def test_tests_of_the_same_name_in_two_classes_are_tracked_separately() -> None:
    old = "class A:\n    def test_x(self):\n        assert 1\n\nclass B:\n    def test_x(self):\n        assert 2\n"
    new = "class A:\n    def test_x(self):\n        assert 1\n"
    kinds = {f.kind for f in find_test_tampering({"tests/test_a.py": old}, {"tests/test_a.py": new})}
    assert "test_removed" in kinds


# ---- benchmark ----------------------------------------------------------------------------------------------------


async def test_skipped_hidden_tests_are_not_a_success(monkeypatch) -> None:
    skipped = parse_junit(
        b'<testsuites><testsuite><testcase classname="tests._hidden.t" name="test_a" file="tests/_hidden/t.py">'
        b'<skipped message="no"/></testcase></testsuite></testsuites>'
    )
    passed = parse_junit(
        b'<testsuites><testsuite><testcase classname="tests.t" name="test_b" file="tests/t.py"/>'
        b"</testsuite></testsuites>"
    )

    async def fake_pytest(_backend, _task, _archive, *, selection=(), **_kw):
        return None, (skipped if selection else passed)

    monkeypatch.setattr("engineering_agents.evals.runner.run_pytest", fake_pytest)

    class Store:
        def diff(self, *_a: Any) -> str:
            return ""

        def archive(self, *_a: Any) -> bytes:
            return b""

    task = load_tasks(split="dev", ids=["shopapi-coupon-max-redemptions"])[0].model_copy(update={"probes": []})
    s = state()
    s.outcome = Outcome.DELIVERED
    s.delivery = Delivery(branch="b", commit="c", pr_title="t", pr_body_artifact="a")
    result = TaskResult(
        task_id="t", split="dev", category="bug_fix", repo="r", mode="graph", expected_outcome="resolved"
    )
    await evaluate(task, s, Store(), None, result)  # type: ignore[arg-type]
    assert not result.resolved


class Driver:
    def __init__(self, fail_first: int = 0) -> None:
        self.fail_first = fail_first
        self.seen: list[str] = []
        self.modes: list[Mode] = []

    async def run(self, spec: TaskSpecInput, task: Any) -> TaskState:
        self.seen.append(spec.task_id)
        self.modes.append(spec.mode)
        s = TaskState(spec=spec, base_sha="b", head="b", outcome=Outcome.ESCALATED, outcome_reason="no")
        if len(self.seen) <= self.fail_first:
            node = sv._add(s, NodeKind.INTAKE)
            node.status = NodeStatus.FAILED
            node.error = "LLMError: openai_compat: APIConnectionError: Connection error."
        return s


async def test_an_outage_stops_the_run_and_resume_finishes_it(make_repo, tmp_path: Path) -> None:
    store, _ = make_repo()
    ids = ["ledger-aging-buckets", "ledger-csv-export-quoting", "shopapi-cancel-twice"]
    output = tmp_path / "run.json"
    config = BenchConfig(ids=ids, mode=Mode.LINEAR, concurrency=1, code_version="abc", model_strong="m")
    first = Driver(fail_first=1)
    run = await run_benchmark(config, driver=first, store=store, sandbox=None, output=output, progress=lambda _: None)  # type: ignore[arg-type]
    assert run.interrupted and run.finished_at is None and not run.results and len(first.seen) == 1

    second = Driver()
    flags = BenchConfig(ids=[], mode=Mode.GRAPH, concurrency=2, code_version="abc", model_strong="m")
    done = await run_benchmark(
        flags,
        driver=second,
        store=store,
        sandbox=None,
        resume=run.run_id,
        output=output,
        progress=lambda _: None,  # type: ignore[arg-type]
    )
    assert done.finished_at and not done.interrupted and len(done.results) == 3 and done.resumes == 1
    assert set(second.modes) == {Mode.LINEAR}  # the saved run's mode, not the flags
    assert not set(first.seen) & set(second.seen)  # retried tasks start from a clean id and repository

    with pytest.raises(ValueError, match="code_version"):
        await run_benchmark(
            BenchConfig(code_version="other"),
            driver=Driver(),
            store=store,
            sandbox=None,
            resume=run.run_id,
            output=output,  # type: ignore[arg-type]
        )
    assert BenchRun.model_validate_json(output.read_text(encoding="utf-8")).resumes == 1


def test_model_output_errors_are_not_outages() -> None:
    s = state()
    node = sv._add(s, NodeKind.INTAKE)
    node.error = "LLMError: openai_compat: InternalServerError: Error code: 500 - XML syntax error on line 3"
    assert infrastructure_error(s) == ""
    node.error = "LLMError: openai_compat: APITimeoutError: Request timed out."
    assert infrastructure_error(s)


# ---- deployment ---------------------------------------------------------------------------------------------------


def test_every_tool_that_runs_a_command_goes_to_the_sandbox_queue() -> None:
    executing = {name for name, spec in REGISTRY.items() if spec.category == "exec"} | {"format_files"}
    assert executing == SANDBOX_TOOLS


@pytest.mark.parametrize(
    ("tool", "queue"), [("run_python", "sandbox"), ("format_files", "sandbox"), ("read_file", "agents")]
)
async def test_temporal_routes_tools_to_the_right_worker(tool: str, queue: str) -> None:
    seen: list[str] = []
    executor = TemporalExecutor(None, "agents", "sandbox")  # type: ignore[arg-type]

    async def activity(_name: str, _inp: Any, _out: Any, chosen: str) -> Any:
        seen.append(chosen)
        return ToolCallOutput(ok=True, content="")

    executor._activity = activity  # type: ignore[method-assign]
    await executor.tool_call(
        ToolCallInput(
            task_id="t",
            node_id="n",
            agent="implementation",
            transcript_id="t/n",
            seq=1,
            step=1,
            call=ToolCall(id="c", name=tool),
            repo="r",
            profile="r",
            base_sha="b",
            tree="b",
        )
    )
    assert seen == [queue]


def test_postgres_values_lose_nul_characters() -> None:
    assert clean({"a\x00": ["x\x00y", {"b": "c\x00"}], "n": 1}) == {"a": ["xy", {"b": "c"}], "n": 1}


def test_failure_class_values_of_triage_are_valid() -> None:
    for value in ("code_defect", "test_defect", "environment", "spec_conflict", "flaky"):
        assert FailureClass(value)


async def test_the_task_budget_holds_inside_a_node() -> None:
    reads = [[("read_file", {"path": f"{i}.py"})] for i in range(20)]
    ex = Executor(reads, lambda _: ToolCallOutput(ok=True, content="x"))
    outcome = await run_agent(ex, agent(max_llm_calls=3))
    assert not outcome.ok and "budget" in outcome.error and outcome.usage.llm_calls == 3

    expired = Executor(reads, lambda _: ToolCallOutput(ok=True, content="x"))
    outcome = await run_agent(expired, agent(deadline=NOW))
    assert not outcome.ok and "budget" in outcome.error and outcome.usage.llm_calls == 0

    edits = Executor([[("replace_in_file", {"path": "a.py"})]] * 5)
    outcome = await run_agent(edits, agent(agent="implementation", max_llm_calls=2))
    assert (
        outcome.ok and outcome.tree == "T0++" and "budget" in outcome.output["summary"]
    )  # the work goes to validation
