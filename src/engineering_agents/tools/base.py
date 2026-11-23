"""Tool contract: typed input, policy check, bounded output, checkpoint after writes, audit record."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from engineering_agents.llm.coerce import coerce_for
from engineering_agents.repo.store import RepoStore, Workspace
from engineering_agents.sandbox.base import SandboxBackend

MAX_CONTENT = 8_000

Category = Literal["read", "write", "exec"]


class ToolOutput(BaseModel):
    ok: bool
    content: str
    data: dict[str, Any] = {}
    error: str = ""
    denied: bool = False
    changed: bool = False
    tree_out: str = ""
    artifact: str = ""
    sandbox_runs: int = 0
    sandbox_seconds: float = 0.0
    duration_s: float = 0.0
    transient: bool = False  # an infrastructure problem or a time/memory limit: the same call may give another result


@dataclass
class Scope:
    """What a node may change. Empty ``files`` and ``dirs`` with ``unrestricted`` means anything (single agent)."""

    files: list[str] = field(default_factory=list)
    dirs: list[str] = field(default_factory=list)
    tests_only: bool = False
    unrestricted: bool = False


@dataclass
class ToolContext:
    task_id: str
    node_id: str
    agent: str
    repo: str
    profile: str
    base_sha: str
    tree: str
    step: int
    store: RepoStore
    workspace: Workspace
    sandbox: SandboxBackend | None
    scope: Scope = field(default_factory=Scope)
    put_artifact: Callable[[str, bytes, str], str] | None = None
    wheelhouse: dict[str, list[str]] = field(default_factory=dict)


Handler = Callable[[ToolContext, Any], Awaitable[ToolOutput]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    model: type[BaseModel]
    category: Category
    handler: Handler

    def schema(self) -> dict[str, Any]:
        schema = self.model.model_json_schema()
        schema.pop("title", None)
        return {"name": self.name, "description": self.description, "parameters": schema}


REGISTRY: dict[str, ToolSpec] = {}


def tool(name: str, description: str, model: type[BaseModel], category: Category) -> Callable[[Handler], Handler]:
    def register(handler: Handler) -> Handler:
        REGISTRY[name] = ToolSpec(name, description, model, category, handler)
        return handler

    return register


def bounded(text: str, limit: int = MAX_CONTENT) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    keep = limit // 2
    return f"{text[:keep]}\n... [{len(text) - limit} characters omitted] ...\n{text[-keep:]}", True


class PolicyDenied(Exception):
    pass


def canonical_path(path: str) -> str:
    """The one spelling of a repository path that policy decisions are made on: forward slashes, no ``.`` or empty
    components. The filesystem collapses those, so a check on the raw text could be bypassed with ``tests//x.py``."""
    raw = path.strip().replace("\\", "/")
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if raw.startswith("/") or ".." in parts or (parts and ":" in parts[0]):
        raise PolicyDenied(f"{path!r} is not a path inside the repository")
    return "/".join(parts)


async def invoke(spec: ToolSpec, ctx: ToolContext, raw_args: dict[str, Any]) -> ToolOutput:
    """Validate, authorise and run one tool call. Never raises: errors become tool output the model can read."""
    from engineering_agents.tools.policy import authorize

    started = time.monotonic()
    try:
        args = spec.model.model_validate(coerce_for(spec.model, raw_args))
    except ValidationError as exc:
        errors = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:5])
        return ToolOutput(ok=False, content=f"invalid arguments for {spec.name}: {errors}", error="invalid_arguments")
    try:
        authorize(ctx, spec, args)
    except PolicyDenied as exc:
        return ToolOutput(ok=False, content=f"denied by policy: {exc}", error="policy_denied", denied=True)
    try:
        output = await spec.handler(ctx, args)
    except PolicyDenied as exc:
        return ToolOutput(ok=False, content=f"denied by policy: {exc}", error="policy_denied", denied=True)
    except Exception as exc:  # noqa: BLE001 - tool failures are reported to the agent, not raised
        output = ToolOutput(
            ok=False,
            content=f"{spec.name} failed: {type(exc).__name__}: {exc}"[:2000],
            error=type(exc).__name__,
            transient=True,
        )
    content, truncated = bounded(output.content)
    if truncated and ctx.put_artifact is not None:
        output.artifact = ctx.put_artifact(f"{spec.name}-{ctx.node_id}-{ctx.step}.txt", output.content.encode(), "tool")
        content += f"\n(full output saved as artifact {output.artifact})"
    output.content = content
    output.duration_s = round(time.monotonic() - started, 3)
    return output
