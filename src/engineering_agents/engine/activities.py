"""The activities: every piece of work that touches the outside world (LLM, workspace, sandbox, git, stores).

Each one is idempotent so that a retry after a crash is harmless: model steps and tool calls are keyed by their
position in the transcript (a step that already ran returns its stored result instead of calling the model or the
tool again), commits are deterministic, events carry their sequence number.
"""

from __future__ import annotations

import asyncio
import re
import time
import zlib
from datetime import UTC, datetime

from engineering_agents.agents.context import fit_context
from engineering_agents.agents.loop import Ack
from engineering_agents.agents.specs import AGENTS
from engineering_agents.analysis.pyindex import RepoIndex, is_test_file
from engineering_agents.analysis.security import added_lines, dependency_changes, scan_python, scan_secrets
from engineering_agents.analysis.testedit import has_tests, remove_tests, split_nodeid
from engineering_agents.domain.models import Delivery, Usage
from engineering_agents.engine.messages import (
    ChangeContextIn,
    ChangeContextOut,
    ChecksIn,
    ChecksOut,
    CleanupIn,
    CrossCheckIn,
    CrossCheckOut,
    DeliverIn,
    DeliverOut,
    EventsIn,
    FaultIn,
    MergeIn,
    MergeOut,
    OracleIn,
    RepoContextIn,
    RepoContextOut,
    SetAsideIn,
    TreeOut,
)
from engineering_agents.engine.protocol import (
    LLMStepInput,
    LLMStepOutput,
    ToolCallInput,
    ToolCallOutput,
    TranscriptAppend,
    TranscriptStart,
)
from engineering_agents.engine.runtime import Runtime
from engineering_agents.llm.types import LLMError, LLMRequest, Message, ToolSchema
from engineering_agents.observability.metrics import (
    LLM_CALLS,
    LLM_COST,
    LLM_LATENCY,
    LLM_TOKENS,
    TASKS_FINISHED,
    TOOL_CALLS,
    VALIDATIONS,
)
from engineering_agents.observability.setup import tracer
from engineering_agents.repo.gitutil import GitError, apply_patch
from engineering_agents.repo.store import StoreError
from engineering_agents.tools import impl as _impl  # noqa: F401  (registers the tools)
from engineering_agents.tools.base import REGISTRY, Scope, ToolContext, invoke
from engineering_agents.validation.pipeline import cross_check, run_checks

# Retryable model errors (connection refused, timeouts, 5xx) are retried for about a minute (2+4+8+16+30 s): long
# enough for the SSH tunnel to a rented GPU to reconnect, instead of failing the whole node.
LLM_ATTEMPTS = 6
LLM_BACKOFF_MAX_S = 30


class Activities:
    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    # ---- transcripts -------------------------------------------------------------------------------------------

    async def transcript_start(self, inp: TranscriptStart) -> Ack:
        for seq, message in enumerate(inp.messages):
            self.rt.transcripts.put(inp.transcript_id, seq, message)
        return Ack()

    async def transcript_append(self, inp: TranscriptAppend) -> Ack:
        self.rt.transcripts.put(inp.transcript_id, inp.seq, inp.message)
        return Ack()

    # ---- model step --------------------------------------------------------------------------------------------

    async def llm_step(self, inp: LLMStepInput) -> LLMStepOutput:
        stored = self.rt.transcripts.get(inp.transcript_id, inp.seq)
        if stored is not None and stored.role == "assistant" and stored.meta:
            # the step already ran (worker crashed before reporting): do not call the model again
            output = LLMStepOutput.model_validate(stored.meta["step"])
            output.reused = True
            return output
        messages = self.rt.transcripts.load(inp.transcript_id)[: inp.seq]
        tools = [] if inp.force_finish else [ToolSchema(**REGISTRY[n].schema()) for n in inp.tools if n in REGISTRY]
        tools.append(ToolSchema(name="finish", description=inp.finish_description, parameters=inp.finish_schema))
        agent = AGENTS[inp.agent]
        messages, shortened = fit_context(messages, self.rt.settings.context_budget(), system=agent.system, tools=tools)
        request = LLMRequest(
            role=inp.role,  # type: ignore[arg-type]
            system=agent.system,
            messages=messages,
            tools=tools,
            max_tokens=self.rt.settings.llm_max_output_tokens,
            metadata={"agent": inp.agent, "task": inp.task_id, "node": inp.node_id},
            response_schema=inp.finish_schema if inp.force_finish else None,
            temperature=inp.temperature,
            # a sampled step gets a seed derived from its place in the run, so the same step samples the same way
            seed=None if not inp.temperature else zlib.crc32(f"{inp.transcript_id}#{inp.seq}".encode()),
        )
        response = None
        provider = self.rt.provider.name
        requested = self.rt.settings.model_strong if inp.role == "strong" else self.rt.settings.model_fast
        with tracer.start_as_current_span(
            f"chat {inp.agent}",
            attributes={
                "gen_ai.operation.name": "chat",
                "gen_ai.system": provider,
                "gen_ai.request.model": requested,
                "engineering_agents.task_id": inp.task_id,
                "engineering_agents.node_id": inp.node_id,
                "engineering_agents.agent": inp.agent,
                "engineering_agents.step": inp.seq,
            },
        ) as span:
            for attempt in range(1, LLM_ATTEMPTS + 1):
                try:
                    response = await self.rt.provider.complete(request)
                    break
                except LLMError as exc:
                    if not exc.retryable or attempt == LLM_ATTEMPTS:
                        LLM_CALLS.labels(provider, requested, inp.agent, "error").inc()
                        span.record_exception(exc)
                        raise
                    LLM_CALLS.labels(provider, requested, inp.agent, "retry").inc()
                    await asyncio.sleep(min(LLM_BACKOFF_MAX_S, 2**attempt))
            assert response is not None
            span.set_attribute("gen_ai.response.model", response.model)
            span.set_attribute("gen_ai.usage.input_tokens", response.usage.input_tokens)
            span.set_attribute("gen_ai.usage.output_tokens", response.usage.output_tokens)
            span.set_attribute("gen_ai.response.finish_reasons", [response.stop_reason or ""])
        LLM_CALLS.labels(response.provider, response.model, inp.agent, "ok").inc()
        LLM_TOKENS.labels(response.provider, response.model, "input").inc(
            response.usage.input_tokens + response.usage.cache_read_tokens + response.usage.cache_write_tokens
        )
        LLM_TOKENS.labels(response.provider, response.model, "output").inc(response.usage.output_tokens)
        LLM_COST.labels(response.model).inc(max(0.0, response.cost_usd))
        LLM_LATENCY.labels(response.provider, response.model).observe(response.latency_s)
        usage = Usage(
            llm_calls=1,
            input_tokens=response.usage.input_tokens
            + response.usage.cache_read_tokens
            + response.usage.cache_write_tokens,
            output_tokens=response.usage.output_tokens,
            cost_usd=response.cost_usd,
        )
        notes = list(response.notes)
        if shortened:
            notes.append(f"context: {shortened} older message(s) shortened to fit the window")
        output = LLMStepOutput(
            text=response.text,
            tool_calls=response.tool_calls,
            usage=usage,
            model=response.model,
            stop_reason=response.stop_reason,
            notes=notes,
        )
        message = response.as_message()
        message.meta = {"step": output.model_dump(mode="json")}
        self.rt.transcripts.put(inp.transcript_id, inp.seq, message)
        self.rt.audit.llm_call(
            {
                "task_id": inp.task_id,
                "node_id": inp.node_id,
                "agent": inp.agent,
                "seq": inp.seq,
                "provider": response.provider,
                "model": response.model,
                "input_tokens": response.usage.input_tokens,
                "output_tokens": response.usage.output_tokens,
                "cache_read_tokens": response.usage.cache_read_tokens,
                "cache_write_tokens": response.usage.cache_write_tokens,
                "cost_usd": response.cost_usd,
                "latency_s": response.latency_s,
                "tool_calls": [c.name for c in response.tool_calls],
                "notes": response.notes,
                "ts": datetime.now(UTC).isoformat(),
            }
        )
        return output

    # ---- tool call ---------------------------------------------------------------------------------------------

    async def tool_call(self, inp: ToolCallInput) -> ToolCallOutput:
        stored = self.rt.transcripts.get(inp.transcript_id, inp.seq)
        if stored is not None and stored.role == "tool" and stored.meta:
            output = ToolCallOutput.model_validate(stored.meta["result"])
            output.reused = True
            return output
        call = inp.call
        spec = REGISTRY.get(call.name)
        started = time.monotonic()
        if spec is None:
            output = ToolCallOutput(ok=False, content=f"unknown tool {call.name!r}; use one of the listed tools")
        elif call.parse_error:
            output = ToolCallOutput(ok=False, content=f"{call.name}: {call.parse_error}. Send valid JSON arguments.")
        else:
            workspace = self.rt.workspaces.get(inp.task_id, inp.repo, lane=inp.node_id)
            async with workspace.lock:
                ctx = ToolContext(
                    task_id=inp.task_id,
                    node_id=inp.node_id,
                    agent=inp.agent,
                    repo=inp.repo,
                    profile=inp.profile,
                    base_sha=inp.base_sha,
                    tree=inp.tree,
                    step=inp.step,
                    store=self.rt.store,
                    workspace=workspace,
                    sandbox=self.rt.sandbox,
                    scope=Scope(**inp.scope.model_dump()),
                    put_artifact=lambda name, data, kind: self.rt.artifacts.put(inp.task_id, name, data, kind),
                    wheelhouse=self.rt.wheelhouse,
                )
                with tracer.start_as_current_span(
                    f"tool {call.name}",
                    attributes={
                        "engineering_agents.task_id": inp.task_id,
                        "engineering_agents.node_id": inp.node_id,
                        "engineering_agents.agent": inp.agent,
                    },
                ) as span:
                    result = await invoke(spec, ctx, call.arguments)
                    span.set_attribute("engineering_agents.tool.ok", result.ok)
                    span.set_attribute("engineering_agents.tool.denied", result.denied)
            output = ToolCallOutput(
                ok=result.ok,
                content=result.content,
                tree_out=result.tree_out,
                changed=result.changed,
                denied=result.denied,
                sandbox_runs=result.sandbox_runs,
                sandbox_seconds=result.sandbox_seconds,
                transient=result.transient,
            )
        message = Message(
            role="tool",
            tool_call_id=call.id,
            name=call.name,
            content=output.content,
            is_error=not output.ok,
            meta={"result": output.model_dump(mode="json")},
        )
        self.rt.transcripts.put(inp.transcript_id, inp.seq, message)
        TOOL_CALLS.labels(
            inp.agent, call.name if spec else "unknown", "denied" if output.denied else "ok" if output.ok else "error"
        ).inc()
        self.rt.audit.tool_call(
            {
                "task_id": inp.task_id,
                "node_id": inp.node_id,
                "agent": inp.agent,
                "seq": inp.seq,
                "tool": call.name,
                "arguments": {k: (v if len(str(v)) < 400 else str(v)[:400] + "...") for k, v in call.arguments.items()},
                "ok": output.ok,
                "denied": output.denied,
                "tree_in": inp.tree,
                "tree_out": output.tree_out,
                "duration_s": round(time.monotonic() - started, 3),
                "summary": output.content[:300],
                "ts": datetime.now(UTC).isoformat(),
            }
        )
        return output

    # ---- context for agents ------------------------------------------------------------------------------------

    async def repo_context(self, inp: RepoContextIn) -> RepoContextOut:
        store = self.rt.store
        files = store.list_files(inp.repo, inp.tree)
        sources = {
            p: (store.read_file(inp.repo, inp.tree, p) or b"").decode("utf-8", "replace")
            for p in files
            if p.endswith(".py")
        }
        index = RepoIndex(sources)
        ranked = index.rank(inp.issue, limit=12)
        tops = sorted({p.split("/")[0] + ("/" if "/" in p else "") for p in files})
        docs = []
        for name in ("README.md", "CONTRIBUTING.md"):
            text = store.read_file(inp.repo, inp.tree, name)
            if text:
                docs.append(f"--- {name} ---\n" + text.decode("utf-8", "replace")[:4000])
        overview = "Top level: " + ", ".join(tops) + "\nFiles:\n" + "\n".join(files[:300]) + "\n\n" + "\n\n".join(docs)
        return RepoContextOut(
            overview=overview,
            ranking="\n".join(f"{s:6.2f}  {p}  ({r})" for p, s, r in ranked),
            ranked=[{"path": p, "score": s, "reason": r} for p, s, r in ranked],
            repo_files=files,
            packages=index.packages(),
            related_tests=index.tests_for([p for p, _, _ in ranked[:5]]),
        )

    async def change_context(self, inp: ChangeContextIn) -> ChangeContextOut:
        store = self.rt.store
        diff = store.diff(inp.repo, inp.base, inp.head)
        changed = [c.path for c in store.changed_files(inp.repo, inp.base, inp.head)]
        security = ""
        if inp.security:
            lines = added_lines(diff)
            findings = []
            for path in changed:
                content = store.read_file(inp.repo, inp.head, path)
                if content is None:
                    continue
                text = content.decode("utf-8", "replace")
                if path.endswith(".py"):
                    findings += scan_python(path, text, lines.get(path))
                findings += scan_secrets(path, text, lines.get(path))
            deps = []
            for path in [p for p in changed if "requirements" in p]:
                deps += dependency_changes(
                    (store.read_file(inp.repo, inp.base, path) or b"").decode(),
                    (store.read_file(inp.repo, inp.head, path) or b"").decode(),
                )
            security = "\n".join(f.render() for f in findings)
            if deps:
                security += "\nDependency changes: " + ", ".join(deps)
        return ChangeContextOut(diff=diff[:60_000], changed_files=changed, security=security)

    # ---- deterministic nodes -----------------------------------------------------------------------------------

    async def run_checks(self, inp: ChecksIn) -> ChecksOut:
        with tracer.start_as_current_span(
            f"validate {inp.kind}",
            attributes={"engineering_agents.task_id": inp.task_id, "engineering_agents.tree": inp.tree},
        ) as span:
            out = await run_checks(self.rt, inp)
            span.set_attribute("engineering_agents.validation.ok", out.report.ok)
            span.set_attribute("engineering_agents.validation.failures", len(out.report.failures))
        VALIDATIONS.labels(inp.kind, str(out.report.ok).lower()).inc()
        return out

    async def cross_check(self, inp: CrossCheckIn) -> CrossCheckOut:
        with tracer.start_as_current_span(
            "cross-check", attributes={"engineering_agents.task_id": inp.task_id}
        ) as span:
            out = await cross_check(self.rt, inp)
            span.set_attribute("engineering_agents.cross_check.tests", len(out.tests))
        return out

    async def merge_lanes(self, inp: MergeIn) -> MergeOut:
        store = self.rt.store
        head = inp.base
        conflicts: list[str] = []
        for lane, tree in inp.lanes:
            if not tree or tree == inp.base or tree == head:
                continue
            if head == inp.base:
                head = tree
                continue
            merged = store.merge(inp.repo, inp.base, head, tree)
            if not merged.ok:
                conflicts += [f"{lane}:{path}" for path in merged.conflicts]
                continue
            head = store.commit_tree(inp.repo, merged.tree, [head, tree], f"merge lane {lane}", author="supervisor")
        return MergeOut(ok=not conflicts, head=head, conflicts=conflicts)

    async def deliver(self, inp: DeliverIn) -> DeliverOut:
        store = self.rt.store
        tree = store.tree_of(inp.repo, inp.head)
        message = f"{inp.title}\n\nPrepared by Software Engineering Agents for task {inp.task_id}. Draft: not merged.\n"
        commit = store.commit_tree(inp.repo, tree, [inp.base_sha], message, author="engineering-agents")
        branch = f"engineering-agents/{inp.task_id}"
        store.update_ref(inp.repo, f"refs/heads/{branch}", commit)
        store.update_ref(inp.repo, f"refs/engineering-agents/tasks/{inp.task_id}/head", inp.head)
        artifact = self.rt.artifacts.put(inp.task_id, "pull-request.md", inp.body.encode(), "pr")
        added, deleted = store.numstat(inp.repo, inp.base_sha, commit)
        files = [c.path for c in store.changed_files(inp.repo, inp.base_sha, commit)]
        url = ""
        if self.rt.github is not None:
            url = await self.rt.github.draft_pull_request(branch=branch, title=inp.title, body=inp.body)
        delivery = Delivery(
            branch=branch,
            commit=commit,
            pr_title=inp.title,
            pr_body_artifact=artifact,
            files_changed=files,
            insertions=added,
            deletions=deleted,
            pr_url=url,
        )
        return DeliverOut(delivery=delivery)

    async def oracle_apply(self, inp: OracleIn) -> TreeOut:
        workspace = self.rt.workspaces.get(inp.task_id, inp.repo, lane="oracle")
        async with workspace.lock:
            workspace.sync(inp.base_sha)
            try:
                apply_patch(workspace.path, inp.patch.encode())
            except GitError as exc:
                raise StoreError(f"the reference patch does not apply: {exc.stderr[:500]}") from exc
            tree = workspace.checkpoint(
                inp.base_sha, f"oracle: reference patch\n\nengineering-agents-task: {inp.task_id}", author="oracle"
            )
        return TreeOut(tree=tree)

    async def set_aside_tests(self, inp: SetAsideIn) -> TreeOut:
        """Take the team's own disputed tests out of the change: the test functions are removed (a test file created
        by the change is deleted once it has no test left). Tests of the base commit are never touched."""
        base_files = set(self.rt.store.list_files(inp.repo, inp.base_sha))
        by_file: dict[str, list[str]] = {}
        for nodeid in inp.tests:
            path, _ = split_nodeid(nodeid)
            if path not in base_files and is_test_file(path):
                by_file.setdefault(path, []).append(nodeid)
        removed: list[str] = []
        workspace = self.rt.workspaces.get(inp.task_id, inp.repo, lane="set-aside")
        async with workspace.lock:
            workspace.sync(inp.tree)
            for path, nodeids in sorted(by_file.items()):
                target = workspace.resolve_path(path)
                if not target.is_file():
                    continue
                try:
                    text, done = remove_tests(target.read_text(encoding="utf-8"), nodeids)
                except (SyntaxError, UnicodeDecodeError):  # a module that does not parse: nothing to take out safely
                    continue
                if not done:
                    continue
                removed += done
                if has_tests(text):
                    target.write_text(text, encoding="utf-8", newline="\n")
                else:
                    target.unlink()
            if not removed:
                return TreeOut(tree=inp.tree, detail="")
            tree = workspace.checkpoint(
                inp.tree, "set aside disputed tests\n\n" + "\n".join(removed), author="orchestrator"
            )
        return TreeOut(tree=tree, detail="\n".join(removed))

    async def inject_fault(self, inp: FaultIn) -> TreeOut:
        """Demo mode: mutate the first changed comparison or number in the implementation, visibly marked."""
        store = self.rt.store
        diff = store.diff(inp.repo, inp.base, inp.tree)
        lines = added_lines(diff)
        workspace = self.rt.workspaces.get(inp.task_id, inp.repo, lane="fault")
        async with workspace.lock:
            workspace.sync(inp.tree)
            for path, numbers in sorted(lines.items()):
                if not path.endswith(".py") or is_test_file(path):
                    continue
                target = workspace.resolve_path(path)
                text_lines = target.read_text(encoding="utf-8").splitlines(keepends=True)
                for number in sorted(numbers):
                    line = text_lines[number - 1]
                    if line.lstrip().startswith(("#", '"', "'", "def ", "class ", "import ", "from ")):
                        continue
                    mutated = _mutate(line)
                    if mutated != line:
                        text_lines[number - 1] = mutated
                        target.write_text("".join(text_lines), encoding="utf-8", newline="\n")
                        tree = workspace.checkpoint(inp.tree, "demo: injected fault", author="fault-injector")
                        return TreeOut(tree=tree, detail=f"{path}:{number}: {line.strip()} -> {mutated.strip()}")
        return TreeOut(tree=inp.tree, detail="nothing to mutate")

    # ---- bookkeeping -------------------------------------------------------------------------------------------

    async def record_events(self, inp: EventsIn) -> Ack:
        self.rt.events.record(inp.task_id, inp.events, inp.state)
        for event in inp.events:
            if event["type"] == "task_finished":
                mode = str(((inp.state or {}).get("spec") or {}).get("mode", ""))
                TASKS_FINISHED.labels(str(event["payload"].get("outcome", "")), mode).inc()
        return Ack()

    async def cleanup(self, inp: CleanupIn) -> Ack:
        self.rt.workspaces.cleanup(inp.task_id)
        return Ack()

    def registry(self) -> dict[str, object]:
        return {
            "transcript_start": self.transcript_start,
            "transcript_append": self.transcript_append,
            "llm_step": self.llm_step,
            "tool_call": self.tool_call,
            "repo_context": self.repo_context,
            "change_context": self.change_context,
            "run_checks": self.run_checks,
            "cross_check": self.cross_check,
            "merge_lanes": self.merge_lanes,
            "deliver": self.deliver,
            "oracle_apply": self.oracle_apply,
            "set_aside_tests": self.set_aside_tests,
            "inject_fault": self.inject_fault,
            "record_events": self.record_events,
            "cleanup": self.cleanup,
        }


def _mutate(line: str) -> str:
    for old, new in ((">=", ">"), ("<=", "<"), (" > ", " >= "), (" < ", " <= "), ("==", "!=")):
        if old in line:
            return line.replace(old, new, 1)
    match = re.search(r"(?<![\w.])(\d+)(?![\w.])", line)
    if match:
        value = int(match.group(1))
        return line[: match.start()] + str(value + 1) + line[match.end() :]
    return line
