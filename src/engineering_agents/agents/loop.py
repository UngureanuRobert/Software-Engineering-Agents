"""The agent loop: model step -> tool calls -> model step ... -> ``finish``.

Deterministic and engine-agnostic: every model step and every tool call goes through the executor, so under Temporal
each one is a separate, retryable activity and a crashed worker resumes at the next step. Tool calls run one at a
time so the workspace checkpoint advances deterministically (each write returns the next tree).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, ValidationError

from engineering_agents.agents.specs import AGENTS
from engineering_agents.domain.models import Usage
from engineering_agents.engine.protocol import (
    Executor,
    LLMStepInput,
    ScopeModel,
    ToolCallInput,
    TranscriptAppend,
    TranscriptStart,
)
from engineering_agents.llm.coerce import coerce_for, example_for
from engineering_agents.llm.types import Message

MAX_TEXT_NUDGES = 2
EDITING_AGENTS = {"implementation", "test_engineer", "engineer"}  # their work is the tree, not the report


class AgentRun(BaseModel):
    task_id: str
    node_id: str
    agent: str
    prompt: str
    repo: str
    profile: str
    base_sha: str
    tree: str
    lane: str = "main"
    scope: ScopeModel = Field(default_factory=ScopeModel)
    max_steps: int | None = None
    max_tool_calls: int = 120


class AgentOutcome(BaseModel):
    ok: bool
    output: dict[str, Any] = Field(default_factory=dict)
    tree: str
    usage: Usage = Field(default_factory=Usage)
    error: str = ""
    steps: int = 0
    transcript_id: str = ""


class Ack(BaseModel):
    ok: bool = True


def finish_schema(model: type[BaseModel]) -> dict[str, Any]:
    schema = model.model_json_schema()
    schema.pop("title", None)
    return schema


def shape_hints(model: type[BaseModel], exc: ValidationError) -> str:
    """For fields sent in the wrong shape, the JSON shape they need (small models repeat a vague error)."""
    hints: dict[str, str] = {}
    for error in exc.errors():
        field = str(error["loc"][0]) if error["loc"] else ""
        if (
            field in model.model_fields
            and field not in hints
            and error["type"] in ("list_type", "dict_type", "model_type")
        ):
            hints[field] = example_for(model.model_fields[field].annotation)
    if not hints:
        return ""
    return ". Send JSON values, not text: " + "; ".join(f"{k} = {v}" for k, v in hints.items())


async def run_agent(ex: Executor, run: AgentRun) -> AgentOutcome:
    agent = AGENTS[run.agent]
    transcript_id = f"{run.task_id}/{run.node_id}"
    await ex.call(
        "transcript_start",
        TranscriptStart(transcript_id=transcript_id, messages=[Message(role="user", content=run.prompt)]),
        Ack,
    )
    seq = 1
    tree = run.tree
    usage = Usage()
    nudges = 0
    max_steps = run.max_steps or agent.max_steps
    schema = finish_schema(agent.output)
    for step in range(1, max_steps + 1):
        if step == max_steps:
            await ex.call(
                "transcript_append",
                TranscriptAppend(
                    transcript_id=transcript_id,
                    seq=seq,
                    message=Message(
                        role="system", content="This is your last step. Call `finish` now with what you have."
                    ),
                ),
                Ack,
            )
            seq += 1
        out = await ex.llm_step(
            LLMStepInput(
                task_id=run.task_id,
                node_id=run.node_id,
                agent=run.agent,
                transcript_id=transcript_id,
                seq=seq,
                tools=agent.tools,
                finish_schema=schema,
                finish_description=agent.finish_description,
                role=agent.role,
            )
        )
        usage = usage.add(out.usage)
        seq += 1
        if not out.tool_calls:
            nudges += 1
            if nudges > MAX_TEXT_NUDGES:
                return AgentOutcome(
                    ok=False,
                    tree=tree,
                    usage=usage,
                    error="the agent stopped calling tools",
                    steps=step,
                    transcript_id=transcript_id,
                )
            await ex.call(
                "transcript_append",
                TranscriptAppend(
                    transcript_id=transcript_id,
                    seq=seq,
                    message=Message(role="user", content="Continue with tool calls; when you are done, call `finish`."),
                ),
                Ack,
            )
            seq += 1
            continue
        finished: dict[str, Any] | None = None
        for call in out.tool_calls:
            if call.name == "finish":
                error = call.parse_error
                if not error:
                    try:
                        arguments = coerce_for(agent.output, call.arguments)
                        finished = agent.output.model_validate(arguments).model_dump(mode="json")
                    except ValidationError as exc:
                        error = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:6])
                        error += shape_hints(agent.output, exc)
                content = (
                    f"invalid finish output: {error}. Call finish again with corrected arguments."
                    if error
                    else "accepted"
                )
                await ex.call(
                    "transcript_append",
                    TranscriptAppend(
                        transcript_id=transcript_id,
                        seq=seq,
                        message=Message(
                            role="tool", tool_call_id=call.id, name="finish", content=content, is_error=bool(error)
                        ),
                    ),
                    Ack,
                )
                seq += 1
                continue
            if finished is not None or usage.tool_calls >= run.max_tool_calls:
                reason = (
                    "skipped: finish was already called" if finished is not None else "skipped: tool budget used up"
                )
                await ex.call(
                    "transcript_append",
                    TranscriptAppend(
                        transcript_id=transcript_id,
                        seq=seq,
                        message=Message(
                            role="tool", tool_call_id=call.id, name=call.name, content=reason, is_error=True
                        ),
                    ),
                    Ack,
                )
                seq += 1
                continue
            result = await ex.tool_call(
                ToolCallInput(
                    task_id=run.task_id,
                    node_id=run.node_id,
                    agent=run.agent,
                    transcript_id=transcript_id,
                    seq=seq,
                    step=step,
                    call=call,
                    repo=run.repo,
                    profile=run.profile,
                    base_sha=run.base_sha,
                    tree=tree,
                    lane=run.lane,
                    scope=run.scope,
                )
            )
            seq += 1
            usage.tool_calls += 1
            usage.policy_denials += int(result.denied)
            usage.sandbox_runs += result.sandbox_runs
            usage.sandbox_seconds += result.sandbox_seconds
            if result.tree_out:
                tree = result.tree_out
        if finished is not None:
            return AgentOutcome(
                ok=True, output=finished, tree=tree, usage=usage, steps=step, transcript_id=transcript_id
            )
    if run.agent in EDITING_AGENTS and tree != run.tree:
        # The edits are checkpointed: validation, not the agent's own report, decides whether they are good. Keep
        # them (found on the GPU runs: a test agent ran out of steps after doing the work, and the whole round was
        # thrown away).
        note = f"step limit ({max_steps}) reached before the final report; the changes go to validation"
        return AgentOutcome(
            ok=True,
            output=agent.output.model_validate({"summary": note}).model_dump(mode="json"),
            tree=tree,
            usage=usage,
            steps=max_steps,
            transcript_id=transcript_id,
        )
    return AgentOutcome(
        ok=False,
        tree=tree,
        usage=usage,
        error=f"no finish after {max_steps} steps",
        steps=max_steps,
        transcript_id=transcript_id,
    )
