"""The agent loop: model step -> tool calls -> model step ... -> ``finish``.

Deterministic and engine-agnostic: every model step and every tool call goes through the executor, so under Temporal
each one is a separate, retryable activity and a crashed worker resumes at the next step. Tool calls run one at a
time so the workspace checkpoint advances deterministically (each write returns the next tree).

Guards against the ways local models lose a node (seen on the development tasks and on local checks):
- a few steps before the limit the agent is told how many are left;
- the last step, and the step after two rejected ``finish`` calls in a row, only offer ``finish`` with the answer
  constrained to its schema (the server enforces the JSON shape while the model writes);
- a tool called again with the same arguments on an unchanged checkpoint gets the earlier result back with a note
  instead of running again (the same tests rerun without any edit in between; on a local check, a small model sent
  the same failing edit 25 times in a row). Tool results depend only on their arguments and the checkpoint. After
  LOOP_LIMIT such repeats of one call the next step only offers ``finish`` (a 3B model sent one lookup over 40 times);
- an engineer that must change the repository (``require_change``) cannot finish before it changed a file: on a local
  check two of three engineers and the test agent reported success after reading one file.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from engineering_agents.agents.specs import AGENTS, output_problem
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
from engineering_agents.llm.types import Message, ToolCall

MAX_TEXT_NUDGES = 2
EDITING_AGENTS = {"implementation", "test_engineer", "engineer", "candidate"}  # their work is the tree, not the report
WRAP_UP_STEPS = 4  # the agent is warned this many steps before its limit
FORCE_AFTER_INVALID = 2  # rejected finish calls in a row before the answer is constrained to the schema
MAX_FORCED_ATTEMPTS = 2  # constrained answers that may fail before the node stops spending model calls
LOOP_LIMIT = 5  # repeats of one identical call (same arguments, unchanged checkpoint) before the agent must finish


def step_note(
    step: int, max_steps: int, invalid_finishes: int, agent: str, stalled: bool = False, looping: bool = False
) -> tuple[str, bool]:
    """(orchestrator note before this step, whether the step only offers a schema-constrained ``finish``)."""
    if looping:
        return (
            f"You sent the same call {LOOP_LIMIT + 1} times and got the same result each time. Give your final result "
            "now, based on what you have done and found so far.",
            True,
        )
    if step == max_steps:
        return (
            "This is your last step: no more tool calls. Give your final result now, based on what you have done "
            "and found so far.",
            True,
        )
    if invalid_finishes >= FORCE_AFTER_INVALID:
        return (
            "Your `finish` arguments were rejected twice. Give your final result now, in the required structure.",
            True,
        )
    if stalled:
        return "You answered without calling a tool. Give your final result now, in the required structure.", True
    if max_steps > 2 * WRAP_UP_STEPS and step == max_steps - WRAP_UP_STEPS:
        note = f"{WRAP_UP_STEPS + 1} steps left (of {max_steps}). Wrap up and call `finish`."
        if agent in EDITING_AGENTS:
            note += " Validation runs the whole test suite, lint and type checks after you; do not repeat them all."
        return note, False
    return "", False


def call_key(call: ToolCall, tree: str) -> str:
    return f"{call.name}\n{json.dumps(call.arguments, sort_keys=True, default=str)}\n{tree}"


def repeat_note(earlier: int, repeats: int, ok: bool) -> str:
    note = f"(not run again: you sent this exact call at step {earlier} and no file has changed since; same result"
    if repeats >= 2:
        note += ". Repeating it will not change the result: " + (
            "read the current file content and change your approach"
            if not ok
            else "use what it returned and take the next step (read the code it points to, or make the change)"
        )
    return note + ")"


NO_CHANGE = (
    "you have not changed any file yet, and this task needs a change in the repository. Make the change (edit or "
    "create the files), check it, then call finish"
)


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
    max_llm_calls: int | None = Field(default=None, description="what is left of the task's model call budget")
    temperature: float | None = Field(default=None, description="None: the configured temperature")
    require_change: bool = Field(default=False, description="finish is refused while the checkpoint is unchanged")
    deadline: datetime | None = Field(default=None, description="when the task's wall clock budget ends")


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
    invalid_finishes = 0
    forced_failures = 0
    known_results: dict[str, tuple[int, str, bool, int]] = {}  # call_key -> (step, content, ok, repeats)
    max_steps = run.max_steps or agent.max_steps
    schema = finish_schema(agent.output)
    stop_reason = f"no finish after {max_steps} steps"
    steps_used = max_steps
    looping = False
    for step in range(1, max_steps + 1):
        # the budgets hold inside a node too: one agent must not spend far past them before the supervisor looks again
        over_calls = run.max_llm_calls is not None and usage.llm_calls >= run.max_llm_calls
        if over_calls or (run.deadline is not None and ex.now() >= run.deadline):
            stop_reason, steps_used = "the task budget is used up", step - 1
            break
        note, force = step_note(
            step, max_steps, invalid_finishes, run.agent, stalled=nudges >= MAX_TEXT_NUDGES, looping=looping
        )
        looping = False
        if note:
            await ex.call(
                "transcript_append",
                TranscriptAppend(transcript_id=transcript_id, seq=seq, message=Message(role="system", content=note)),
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
                force_finish=force,
                temperature=run.temperature,
            )
        )
        usage = usage.add(out.usage)
        seq += 1
        if not out.tool_calls:
            nudges += 1
            if force:
                forced_failures += 1
                if forced_failures >= MAX_FORCED_ATTEMPTS:
                    stop_reason, steps_used = "the agent stopped calling tools", step
                    break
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
        nudges = 0  # only answers without a tool call in a row count as stalling
        finished: dict[str, Any] | None = None
        for call in out.tool_calls:
            if call.name == "finish":
                error = call.parse_error
                if not error:
                    try:
                        arguments = coerce_for(agent.output, call.arguments)
                        output = agent.output.model_validate(arguments)
                        # under constraint the answer is taken as it is; the orchestrator's checks still apply
                        error = "" if force else output_problem(output)
                        if not error and not force and run.require_change and tree == run.tree:
                            error = NO_CHANGE
                        finished = None if error else output.model_dump(mode="json")
                    except ValidationError as exc:
                        error = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:6])
                        error += shape_hints(agent.output, exc)
                invalid_finishes = invalid_finishes + 1 if error else 0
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
            if finished is not None or force or usage.tool_calls >= run.max_tool_calls:
                if finished is not None:
                    reason = "skipped: finish was already called"
                elif force:
                    reason = "skipped: this step only accepts `finish`"
                else:
                    reason = "skipped: tool budget used up"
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
            key = call_key(call, tree)
            if key in known_results:
                earlier, content, ok, repeats = known_results[key]
                known_results[key] = (earlier, content, ok, repeats + 1)
                looping = looping or repeats + 1 >= LOOP_LIMIT
                content = f"{repeat_note(earlier, repeats + 1, ok)}\n{content}"
                await ex.call(
                    "transcript_append",
                    TranscriptAppend(
                        transcript_id=transcript_id,
                        seq=seq,
                        message=Message(
                            role="tool",
                            tool_call_id=call.id,
                            name=call.name,
                            content=content,
                            is_error=not ok,
                        ),
                    ),
                    Ack,
                )
                seq += 1
                usage.tool_calls += 1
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
            # nothing changed: the same call would give the same result, unless the failure was the infrastructure's
            # or the call could not even be read
            if not (result.denied or result.transient or call.parse_error) and result.tree_out in ("", tree):
                known_results[key] = (step, result.content, result.ok, 0)
            if result.tree_out:
                tree = result.tree_out
        if finished is not None:
            return AgentOutcome(
                ok=True, output=finished, tree=tree, usage=usage, steps=step, transcript_id=transcript_id
            )
        if force:
            forced_failures += 1
            if forced_failures >= MAX_FORCED_ATTEMPTS:
                stop_reason, steps_used = f"no valid report after {forced_failures} constrained answers", step
                break
    if run.agent in EDITING_AGENTS and tree != run.tree:
        # The edits are checkpointed: validation, not the agent's own report, decides whether they are good. Keep
        # them (found on the GPU runs: a test agent ran out of steps after doing the work, and the whole round was
        # thrown away).
        note = f"{stop_reason} (step limit {max_steps}); the changes go to validation without a final report"
        return AgentOutcome(
            ok=True,
            output=agent.output.model_validate({"summary": note}).model_dump(mode="json"),
            tree=tree,
            usage=usage,
            steps=steps_used,
            transcript_id=transcript_id,
        )
    return AgentOutcome(
        ok=False,
        tree=tree,
        usage=usage,
        error=stop_reason,
        steps=steps_used,
        transcript_id=transcript_id,
    )
