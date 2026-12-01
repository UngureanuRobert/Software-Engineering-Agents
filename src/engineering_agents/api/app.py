"""Software Engineering Agents control API: tasks, live events, approvals and clarifications, diffs, artifacts,
traces, transcripts, repositories and benchmark runs; health, readiness and metrics; the dashboard is served from the
same origin."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field, field_validator

from engineering_agents import __version__
from engineering_agents.api.auth import Admin, Operator, Principal, Viewer
from engineering_agents.api.engines import EngineAdapter, NotRunning, make_engine
from engineering_agents.api.readmodel import ReadModel, make_read_model
from engineering_agents.config import Settings, get_settings
from engineering_agents.domain.models import BudgetLimits, Mode, TaskSpecInput
from engineering_agents.engine.runtime import Runtime
from engineering_agents.observability.metrics import API_LATENCY, API_REQUESTS, APPROVALS, TASKS_STARTED
from engineering_agents.observability.setup import configure_tracing, start_metrics_server
from engineering_agents.repo.store import SAFE_NAME, RepoStore, StoreError
from engineering_agents.store.files import FileArtifactStore

log = logging.getLogger("engineering_agents.api")

REF = re.compile(r"^[A-Za-z0-9._/][A-Za-z0-9._/-]{0,199}$")
PROFILE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
TERMINAL = "finished"
RESERVED = {"metrics", "healthz", "readyz", "api"}
BUDGET_CAP = 2  # a task may ask for at most twice the server's default budget


# ---- request bodies -------------------------------------------------------------------------------------------------


class TaskCreate(BaseModel):
    repo: str = Field(max_length=120)
    issue: str = Field(min_length=10, max_length=20_000)
    title: str = Field(default="", max_length=200)
    base_ref: str = Field(default="main", max_length=200)
    mode: Literal["graph", "linear", "single"] = "graph"
    profile: str = Field(default="", max_length=40)
    labels: list[str] = Field(default_factory=list, max_length=20)
    budgets: dict[str, int] = Field(default_factory=dict)

    @field_validator("base_ref")
    @classmethod
    def _ref(cls, value: str) -> str:
        if not REF.match(value) or ".." in value:
            raise ValueError("invalid git ref")
        return value

    @field_validator("profile")
    @classmethod
    def _profile(cls, value: str) -> str:
        if value and not PROFILE.match(value):
            raise ValueError("invalid sandbox profile")
        return value


class ApprovalDecision(BaseModel):
    decision: Literal["approve", "reject"]
    reason: str = Field(default="", max_length=2_000)


class ClarificationReply(BaseModel):
    answer: str = Field(default="", max_length=10_000)
    decline: bool = False


class RepositoryCreate(BaseModel):
    name: str = Field(max_length=120)
    source: str = Field(max_length=500)


# ---- helpers --------------------------------------------------------------------------------------------------------


def _budgets(settings: Settings, overrides: dict[str, int]) -> BudgetLimits:
    defaults = BudgetLimits(**settings.budgets.model_dump())
    data = defaults.model_dump()
    for key, value in overrides.items():
        if key not in data:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"unknown budget {key!r}")
        if not 1 <= value <= data[key] * BUDGET_CAP:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, f"budget {key} must be between 1 and {data[key] * BUDGET_CAP}"
            )
        data[key] = value
    return BudgetLimits(**data)


def _validate_source(settings: Settings, source: str) -> str:
    """https git URLs, or directories/repositories under the configured import roots. Nothing else: no file://,
    ssh, ext:: transports, no option-looking arguments, no paths outside the roots."""
    if source.startswith("-"):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid source")
    parsed = urlparse(source)
    if parsed.scheme == "https" and parsed.netloc and not parsed.username:
        return source
    if parsed.scheme and len(parsed.scheme) > 1:  # "C:" is a drive letter, not a scheme
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "only https URLs or local import roots")
    path = Path(source).resolve()
    if not path.is_dir() or not any(path.is_relative_to(root) for root in settings.allowed_import_roots()):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "path is not under an allowed import root")
    return str(path)


def _state(rm: ReadModel, task_id: str) -> dict[str, Any]:
    task = rm.get_task(task_id)
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such task")
    return task


def _approval(state: dict[str, Any], approval_id: str) -> dict[str, Any]:
    for approval in state.get("approvals", []):
        if approval["id"] == approval_id:
            return dict(approval)
    raise HTTPException(status.HTTP_404_NOT_FOUND, "no such approval")


async def _signal(call: Awaitable[None]) -> None:
    try:
        await call
    except NotRunning as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, f"the task is not running: {exc}") from exc


def _artifact_response(data: bytes) -> Response:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return Response(
            data,
            media_type="application/octet-stream",
            headers={"Content-Disposition": "attachment; filename=artifact"},
        )
    # agent-produced content is untrusted: always plain text, never rendered as HTML by the browser
    return PlainTextResponse(text)


# ---- the application ------------------------------------------------------------------------------------------------


def create_app(
    settings: Settings | None = None,
    *,
    runtime: Runtime | None = None,
    engine: EngineAdapter | None = None,
    read_model: ReadModel | None = None,
) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if app.state.read_model is None:
            app.state.read_model = make_read_model(settings)
        if app.state.engine is None:
            app.state.engine = await make_engine(settings, runtime)
        start_metrics_server(settings)  # a separate, cluster-internal port when ENGINEERING_AGENTS_METRICS_PORT is set
        log.info("Software Engineering Agents API ready (engine=%s, store=%s)", app.state.engine.name, settings.store)
        try:
            yield
        finally:
            await app.state.engine.close()
            app.state.read_model.close()

    app = FastAPI(
        title="Software Engineering Agents",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.read_model = read_model
    app.state.repos = RepoStore(settings.repos_dir)
    app.state.artifacts = runtime.artifacts if runtime is not None else FileArtifactStore(settings.artifacts_dir)

    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_methods=["GET", "POST"],
            allow_headers=["authorization", "x-api-key", "content-type", "last-event-id"],
        )

    @app.middleware("http")
    async def observe(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        started = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        path = getattr(route, "path", "unmatched")
        API_REQUESTS.labels(request.method, path, str(response.status_code)).inc()
        API_LATENCY.labels(path).observe(time.perf_counter() - started)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
            "frame-ancestors 'none'",
        )
        return response

    def rm() -> ReadModel:
        model: ReadModel = app.state.read_model
        return model

    def eng() -> EngineAdapter:
        adapter: EngineAdapter = app.state.engine
        return adapter

    # ---- health --------------------------------------------------------------------------------------------------

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz() -> JSONResponse:
        checks: dict[str, str] = {}
        try:
            await asyncio.to_thread(rm().ping)
            checks["store"] = "ok"
        except Exception as exc:  # noqa: BLE001 - readiness reports, never raises
            checks["store"] = f"error: {type(exc).__name__}"
        try:
            await asyncio.wait_for(eng().ready(), timeout=3)
            checks["engine"] = "ok"
        except Exception as exc:  # noqa: BLE001
            checks["engine"] = f"error: {type(exc).__name__}"
        if settings.env == "prod" and not settings.role_keys():
            checks["auth"] = "error: ENGINEERING_AGENTS_API_KEYS is empty"
        ok = all(v == "ok" for v in checks.values())
        return JSONResponse({"ready": ok, "checks": checks}, status_code=200 if ok else 503)

    if settings.api_metrics_public:

        @app.get("/metrics", include_in_schema=False)
        def metrics() -> Response:
            return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    api = APIRouter(prefix="/api/v1")

    @api.get("/me")
    def me(principal: Viewer) -> Principal:
        return principal

    @api.get("/info")
    def info(principal: Viewer) -> dict[str, Any]:
        return {
            "version": __version__,
            "engine": eng().name,
            "store": settings.store,
            "sandbox_backend": settings.sandbox_backend,
            "llm_provider": settings.llm_provider,
            "model_strong": settings.model_strong,
            "model_fast": settings.model_fast,
            "budgets": settings.budgets.model_dump(),
        }

    # ---- repositories --------------------------------------------------------------------------------------------

    @api.get("/repositories")
    def repositories(principal: Viewer) -> list[dict[str, Any]]:
        store: RepoStore = app.state.repos
        out = []
        for name in store.names():
            try:
                head = store.resolve(name, "HEAD")
            except (StoreError, RuntimeError):
                head = None
            out.append({"name": name, "head": head})
        return out

    @api.post("/repositories", status_code=status.HTTP_201_CREATED)
    async def register_repository(body: RepositoryCreate, principal: Admin) -> dict[str, Any]:
        if not SAFE_NAME.match(body.name):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid repository name")
        source = _validate_source(settings, body.source)
        store: RepoStore = app.state.repos
        try:
            head = await asyncio.to_thread(store.register, body.name, source)
        except StoreError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "could not import the repository") from exc
        await asyncio.to_thread(rm().add_repository, body.name, body.source, head)
        log.info("repository %s registered by %s", body.name, principal.name)
        return {"name": body.name, "head": head}

    # ---- tasks ---------------------------------------------------------------------------------------------------

    @api.get("/tasks")
    def list_tasks(
        principal: Viewer,
        status_: str | None = Query(default=None, alias="status"),
        repo: str | None = None,
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> list[dict[str, Any]]:
        return rm().list_tasks(status=status_, repo=repo, limit=limit, offset=offset)

    @api.post("/tasks", status_code=status.HTTP_201_CREATED)
    async def create_task(body: TaskCreate, principal: Operator) -> dict[str, Any]:
        store: RepoStore = app.state.repos
        if not SAFE_NAME.match(body.repo) or not store.exists(body.repo):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"unknown repository {body.repo!r}")
        try:
            await asyncio.to_thread(store.resolve, body.repo, body.base_ref)
        except (StoreError, RuntimeError) as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"unknown ref {body.base_ref!r}") from exc
        spec = TaskSpecInput(
            task_id=f"t-{secrets.token_hex(6)}",
            repo=body.repo,
            base_ref=body.base_ref,
            issue=body.issue,
            title=body.title,
            mode=Mode(body.mode),
            budgets=_budgets(settings, body.budgets),
            profile=body.profile,
            labels=body.labels,
        )
        return await _start(spec, principal)

    async def _start(spec: TaskSpecInput, principal: Principal) -> dict[str, Any]:
        workflow_id = f"task-{spec.task_id}" if eng().name == "temporal" else f"local-{spec.task_id}"
        await asyncio.to_thread(
            rm().create, spec.model_dump(mode="json"), created_by=principal.name, workflow_id=workflow_id
        )
        try:
            await eng().start(spec)
        except Exception as exc:
            # the engine never took the task: withdraw it instead of leaving a task that stays "created" forever
            await asyncio.to_thread(rm().discard, spec.task_id)
            log.error("task %s could not be started: %s", spec.task_id, exc)
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "the execution engine is unavailable") from exc
        TASKS_STARTED.labels(spec.mode.value, eng().name).inc()
        log.info("task %s started by %s on %s", spec.task_id, principal.name, spec.repo)
        return {"task_id": spec.task_id, "workflow_id": workflow_id, "status": "created"}

    @api.get("/tasks/{task_id}")
    def get_task(task_id: str, principal: Viewer) -> dict[str, Any]:
        return _state(rm(), task_id)

    @api.get("/tasks/{task_id}/events")
    def task_events(
        task_id: str,
        principal: Viewer,
        after: int = Query(default=0, ge=0),
        limit: int = Query(default=500, ge=1, le=2000),
    ) -> list[dict[str, Any]]:
        if rm().status(task_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such task")
        return rm().events(task_id, after=after, limit=limit)

    @api.get("/tasks/{task_id}/stream")
    async def task_stream(task_id: str, request: Request, principal: Viewer, after: int = Query(default=0, ge=0)):
        """Server-sent events: every task event as it is recorded, then ``event: end`` when the task finishes."""
        if await asyncio.to_thread(rm().status, task_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such task")
        last = request.headers.get("last-event-id", "")
        cursor = max(after, int(last)) if last.isascii() and last.isdigit() else after

        async def produce() -> AsyncIterator[str]:
            nonlocal cursor
            idle = 0
            while not await request.is_disconnected():
                events = await asyncio.to_thread(rm().events, task_id, after=cursor, limit=200)
                for event in events:
                    cursor = event["seq"]
                    yield f"id: {cursor}\ndata: {json.dumps(event, default=str)}\n\n"
                if events:
                    idle = 0
                    continue
                if await asyncio.to_thread(rm().status, task_id) == TERMINAL:
                    yield "event: end\ndata: {}\n\n"
                    return
                idle += 1
                if idle % 15 == 0:
                    yield ": keep-alive\n\n"
                await asyncio.sleep(1.0)

        return StreamingResponse(
            produce(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @api.get("/tasks/{task_id}/diff")
    def task_diff(task_id: str, principal: Viewer) -> PlainTextResponse:
        task = _state(rm(), task_id)
        state = task.get("state") or {}
        base = state.get("base_sha")
        head = (state.get("delivery") or {}).get("commit") or state.get("head")
        if not base or not head or base == head:
            return PlainTextResponse("")
        store: RepoStore = app.state.repos
        return PlainTextResponse(store.diff(task["repo"], base, head), media_type="text/x-diff")

    @api.get("/tasks/{task_id}/artifacts")
    def task_artifacts(task_id: str, principal: Viewer) -> list[dict[str, Any]]:
        _state(rm(), task_id)
        artifacts: FileArtifactStore = app.state.artifacts
        return artifacts.list(task_id)

    @api.get("/artifacts/{artifact_id:path}")
    def artifact(artifact_id: str, principal: Viewer) -> Response:
        artifacts: FileArtifactStore = app.state.artifacts
        try:
            return _artifact_response(artifacts.get(artifact_id))
        except FileNotFoundError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such artifact") from exc

    @api.get("/tasks/{task_id}/trace")
    def task_trace(task_id: str, principal: Viewer) -> dict[str, Any]:
        task = _state(rm(), task_id)
        state = task.get("state") or {}
        return {
            "task_id": task_id,
            "started_at": state.get("started_at"),
            "finished_at": state.get("finished_at"),
            "nodes": state.get("nodes", []),
            "llm_calls": rm().llm_calls(task_id),
            "tool_calls": rm().tool_calls(task_id),
        }

    @api.get("/tasks/{task_id}/nodes/{node_id}/transcript")
    def node_transcript(task_id: str, node_id: str, principal: Viewer) -> list[dict[str, Any]]:
        state = _state(rm(), task_id).get("state") or {}
        if not any(n["id"] == node_id for n in state.get("nodes", [])):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such node")
        return [m.model_dump(mode="json") for m in rm().transcript(f"{task_id}/{node_id}")]

    # ---- people in the loop --------------------------------------------------------------------------------------

    @api.get("/approvals")
    def approvals(principal: Viewer) -> list[dict[str, Any]]:
        return rm().pending_approvals()

    @api.post("/tasks/{task_id}/approvals/{approval_id}", status_code=status.HTTP_202_ACCEPTED)
    async def decide(task_id: str, approval_id: str, body: ApprovalDecision, principal: Operator) -> dict[str, Any]:
        task = await asyncio.to_thread(_state, rm(), task_id)
        approval = _approval(task.get("state") or {}, approval_id)
        if approval["status"] != "pending":
            raise HTTPException(status.HTTP_409_CONFLICT, f"approval already {approval['status']}")
        await _signal(
            eng().approve(
                task_id, approval_id, by=principal.name, reason=body.reason, approve=body.decision == "approve"
            )
        )
        APPROVALS.labels(approval["kind"], body.decision).inc()
        log.info("approval %s/%s: %s by %s", task_id, approval_id, body.decision, principal.name)
        return {"task_id": task_id, "approval_id": approval_id, "decision": body.decision}

    @api.post("/tasks/{task_id}/clarification", status_code=status.HTTP_202_ACCEPTED)
    async def clarify(task_id: str, body: ClarificationReply, principal: Operator) -> dict[str, Any]:
        if await asyncio.to_thread(rm().status, task_id) != "awaiting_clarification":
            raise HTTPException(status.HTTP_409_CONFLICT, "the task is not waiting for a clarification")
        if body.decline:
            await _signal(eng().decline_clarification(task_id))
            return {"task_id": task_id, "declined": True}
        if len(body.answer.strip()) < 2:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "give an answer or decline")
        await _signal(eng().answer(task_id, body.answer))
        return {"task_id": task_id, "answered": True}

    @api.post("/tasks/{task_id}/cancel", status_code=status.HTTP_202_ACCEPTED)
    async def cancel(task_id: str, principal: Operator) -> dict[str, Any]:
        current = await asyncio.to_thread(rm().status, task_id)
        if current is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such task")
        if current == TERMINAL:
            raise HTTPException(status.HTTP_409_CONFLICT, "the task has already finished")
        await _signal(eng().cancel(task_id))
        log.info("task %s cancel requested by %s", task_id, principal.name)
        return {"task_id": task_id, "cancel_requested": True}

    @api.post("/tasks/{task_id}/retry", status_code=status.HTTP_201_CREATED)
    async def retry(task_id: str, principal: Operator) -> dict[str, Any]:
        task = await asyncio.to_thread(_state, rm(), task_id)
        state = task.get("state")
        if task["status"] != TERMINAL or not state:
            raise HTTPException(status.HTTP_409_CONFLICT, "only finished tasks can be retried")
        old = TaskSpecInput.model_validate(state["spec"])
        if old.mode in (Mode.ORACLE, Mode.NOOP):
            raise HTTPException(status.HTTP_409_CONFLICT, "benchmark-only modes cannot be retried from the API")
        spec = old.model_copy(
            update={"task_id": f"t-{secrets.token_hex(6)}", "labels": [*old.labels, f"retry-of:{task_id}"]}
        )
        return await _start(spec, principal)

    # ---- benchmarks ----------------------------------------------------------------------------------------------

    @api.get("/benchmarks")
    def benchmarks(principal: Viewer) -> list[dict[str, Any]]:
        return rm().benchmarks()

    @api.get("/benchmarks/{run_id}")
    def benchmark(run_id: str, principal: Viewer) -> dict[str, Any]:
        run = rm().benchmark(run_id)
        if run is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such benchmark run")
        return run

    app.include_router(api)
    _mount_dashboard(app, settings.dashboard_dir)
    if configure_tracing(settings, "engineering-agents-api"):
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,readyz,metrics")
    return app


def _mount_dashboard(app: FastAPI, dist: Path) -> None:
    index = dist / "index.html"
    if not index.is_file():
        return
    root = dist.resolve()
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> FileResponse:
        if path.startswith("api/") or path in RESERVED:  # backend paths never fall back to the dashboard
            raise HTTPException(status.HTTP_404_NOT_FOUND)
        candidate = (dist / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(root):
            return FileResponse(candidate)
        return FileResponse(index)
