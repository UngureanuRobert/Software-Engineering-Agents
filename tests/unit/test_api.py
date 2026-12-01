"""Control API: authentication and roles, input validation, people-in-the-loop signals, streaming, artifacts,
repository import rules and the dashboard fallback. The engine is a recording fake; the read model is the file one."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from engineering_agents.api.app import create_app
from engineering_agents.api.engines import NotRunning
from engineering_agents.api.readmodel import FileReadModel
from engineering_agents.config import Settings
from engineering_agents.domain.models import TaskSpecInput
from engineering_agents.repo.gitutil import Git, init_bare, snapshot_directory

VIEWER = {"X-API-Key": "view-key"}
OPERATOR = {"Authorization": "Bearer op-key"}
ADMIN = {"X-API-Key": "admin-key"}


class FakeEngine:
    name = "fake"

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.running = True

    async def start(self, spec: TaskSpecInput) -> str:
        self.calls.append(("start", spec))
        return f"fake-{spec.task_id}"

    def _check(self) -> None:
        if not self.running:
            raise NotRunning("gone")

    async def approve(self, task_id: str, approval_id: str, *, by: str, reason: str, approve: bool) -> None:
        self._check()
        self.calls.append(("approve", task_id, approval_id, by, reason, approve))

    async def answer(self, task_id: str, text: str) -> None:
        self._check()
        self.calls.append(("answer", task_id, text))

    async def decline_clarification(self, task_id: str) -> None:
        self._check()
        self.calls.append(("decline", task_id))

    async def cancel(self, task_id: str) -> None:
        self._check()
        self.calls.append(("cancel", task_id))

    async def ready(self) -> None:
        return None

    async def close(self) -> None:
        return None


def _settings(tmp_path: Path, **extra: Any) -> Settings:
    values: dict[str, Any] = {
        "data_dir": tmp_path / "data",
        "api_keys": "view-key:viewer,op-key:operator,admin-key:admin",
        "import_roots": str(tmp_path / "imports"),
        "dashboard_dir": tmp_path / "dist",
        "cors_origins": "",
    }
    values.update(extra)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


@pytest.fixture
def env(tmp_path: Path) -> Any:
    settings = _settings(tmp_path)
    engine = FakeEngine()
    app = create_app(settings, engine=engine, read_model=FileReadModel(settings))
    with TestClient(app) as client:
        yield client, engine, settings


def _repo(settings: Settings, name: str = "demo") -> str:
    source = settings.data_dir.parent / f"src-{name}"
    (source / "app").mkdir(parents=True)
    (source / "app" / "main.py").write_text("print('hi')\n", encoding="utf-8")
    git_dir = settings.repos_dir / f"{name}.git"
    init_bare(git_dir)
    commit, _ = snapshot_directory(git_dir, source, "import")
    Git(git_dir=git_dir).run("update-ref", "refs/heads/main", commit)
    Git(git_dir=git_dir).run("symbolic-ref", "HEAD", "refs/heads/main")
    return commit


def _write_state(settings: Settings, task_id: str, state: dict[str, Any], events: list[dict[str, Any]] = ()) -> None:  # type: ignore[assignment]
    directory = settings.data_dir / "events" / task_id
    directory.mkdir(parents=True, exist_ok=True)
    full = {"spec": {"task_id": task_id, "repo": "demo", "issue": "x" * 20, "mode": "graph"}, **state}
    (directory / "state.json").write_text(json.dumps(full), encoding="utf-8")
    with (directory / "events.jsonl").open("a", encoding="utf-8") as fh:
        for event in events:
            fh.write(json.dumps(event) + "\n")


ISSUE = {"repo": "demo", "issue": "The greeting is wrong, it must say hello."}


# ---- authentication -------------------------------------------------------------------------------------------------


def test_roles(env: Any) -> None:
    client, _engine, settings = env
    _repo(settings)
    assert client.get("/api/v1/tasks").status_code == 401
    assert client.get("/api/v1/tasks", headers={"X-API-Key": "nope"}).status_code == 401
    assert client.get("/api/v1/tasks", headers=VIEWER).status_code == 200
    assert client.get("/api/v1/me", headers=OPERATOR).json()["role"] == "operator"
    assert client.post("/api/v1/tasks", json=ISSUE, headers=VIEWER).status_code == 403
    assert client.post("/api/v1/tasks", json=ISSUE, headers=OPERATOR).status_code == 201
    assert client.post("/api/v1/repositories", json={"name": "x", "source": "y"}, headers=OPERATOR).status_code == 403
    me = client.get("/api/v1/me", headers=VIEWER).json()
    assert "view-key" not in json.dumps(me)  # the key itself never comes back


def test_production_without_keys_fails_closed(tmp_path: Path) -> None:
    settings = _settings(tmp_path, api_keys="", env="prod")
    app = create_app(settings, engine=FakeEngine(), read_model=FileReadModel(settings))
    with TestClient(app) as client:
        assert client.get("/api/v1/tasks").status_code == 401
        ready = client.get("/readyz")
        assert ready.status_code == 503 and ready.json()["checks"]["auth"].startswith("error")
        assert client.get("/healthz").status_code == 200


def test_development_without_keys_is_open(tmp_path: Path) -> None:
    settings = _settings(tmp_path, api_keys="")
    app = create_app(settings, engine=FakeEngine(), read_model=FileReadModel(settings))
    with TestClient(app) as client:
        assert client.get("/api/v1/me").json() == {"name": "local-dev", "role": "admin"}


# ---- tasks ----------------------------------------------------------------------------------------------------------


def test_create_task_validates_and_starts(env: Any) -> None:
    client, engine, settings = env
    _repo(settings)
    bad = [
        {**ISSUE, "repo": "missing"},
        {**ISSUE, "base_ref": "--upload-pack=evil"},
        {**ISSUE, "base_ref": "does-not-exist"},
        {**ISSUE, "issue": "short"},
        {**ISSUE, "mode": "oracle"},
        {**ISSUE, "budgets": {"llm_calls": 10_000}},
        {**ISSUE, "budgets": {"unknown": 1}},
        {**ISSUE, "profile": "../x"},
    ]
    for body in bad:
        assert client.post("/api/v1/tasks", json=body, headers=OPERATOR).status_code == 422, body
    assert engine.calls == []

    created = client.post("/api/v1/tasks", json={**ISSUE, "budgets": {"repairs": 2}}, headers=OPERATOR)
    assert created.status_code == 201
    task_id = created.json()["task_id"]
    (_, spec) = engine.calls[0]
    assert spec.task_id == task_id and spec.budgets.repairs == 2 and spec.oracle_patch is None
    listed = client.get("/api/v1/tasks", headers=VIEWER).json()
    assert [t["task_id"] for t in listed] == [task_id]
    assert listed[0]["status"] == "created" and listed[0]["created_by"].startswith("operator:")
    assert client.get(f"/api/v1/tasks/{task_id}", headers=VIEWER).json()["repo"] == "demo"
    assert client.get("/api/v1/tasks/nope", headers=VIEWER).status_code == 404


def test_approval_flow(env: Any) -> None:
    client, engine, settings = env
    approval = {"id": "ap-1", "kind": "dependency_change", "subject": "ledgerfmt 2.0.0", "status": "pending"}
    _write_state(settings, "t-1", {"status": "awaiting_approval", "approvals": [approval]})
    assert client.get("/api/v1/approvals", headers=VIEWER).json()[0]["approval_id"] == "ap-1"
    url = "/api/v1/tasks/t-1/approvals/ap-1"
    assert client.post(url, json={"decision": "approve"}, headers=VIEWER).status_code == 403
    assert (
        client.post("/api/v1/tasks/t-1/approvals/zz", json={"decision": "approve"}, headers=OPERATOR).status_code == 404
    )
    response = client.post(url, json={"decision": "reject", "reason": "pin 1.x"}, headers=OPERATOR)
    assert response.status_code == 202
    (kind, task_id, approval_id, by, reason, approve) = engine.calls[-1]
    assert (kind, task_id, approval_id, reason, approve) == ("approve", "t-1", "ap-1", "pin 1.x", False)
    assert by.startswith("operator:")

    _write_state(settings, "t-1", {"status": "running", "approvals": [{**approval, "status": "rejected"}]})
    assert client.post(url, json={"decision": "approve"}, headers=OPERATOR).status_code == 409


def test_clarification_and_cancel(env: Any) -> None:
    client, engine, settings = env
    _write_state(settings, "t-2", {"status": "running"})
    assert client.post("/api/v1/tasks/t-2/clarification", json={"answer": "yes"}, headers=OPERATOR).status_code == 409
    _write_state(settings, "t-2", {"status": "awaiting_clarification"})
    assert client.post("/api/v1/tasks/t-2/clarification", json={"answer": " "}, headers=OPERATOR).status_code == 422
    ok = client.post("/api/v1/tasks/t-2/clarification", json={"answer": "10 percent"}, headers=OPERATOR)
    assert ok.status_code == 202 and engine.calls[-1] == ("answer", "t-2", "10 percent")
    client.post("/api/v1/tasks/t-2/clarification", json={"decline": True}, headers=OPERATOR)
    assert engine.calls[-1] == ("decline", "t-2")

    assert client.post("/api/v1/tasks/t-2/cancel", headers=OPERATOR).status_code == 202
    engine.running = False
    assert client.post("/api/v1/tasks/t-2/cancel", headers=OPERATOR).status_code == 409
    _write_state(settings, "t-2", {"status": "finished", "outcome": "cancelled"})
    assert client.post("/api/v1/tasks/t-2/cancel", headers=OPERATOR).status_code == 409


def test_retry_starts_a_new_task_from_the_same_spec(env: Any) -> None:
    client, engine, settings = env
    _write_state(settings, "t-3", {"status": "running"})
    assert client.post("/api/v1/tasks/t-3/retry", headers=OPERATOR).status_code == 409
    _write_state(settings, "t-3", {"status": "finished", "outcome": "escalated"})
    response = client.post("/api/v1/tasks/t-3/retry", headers=OPERATOR)
    assert response.status_code == 201
    (_, spec) = engine.calls[-1]
    assert spec.task_id != "t-3" and "retry-of:t-3" in spec.labels and spec.issue == "x" * 20


def test_events_and_stream(env: Any) -> None:
    client, _engine, settings = env
    events = [
        {"seq": 1, "ts": "2026-11-16T10:00:00+00:00", "type": "task_started", "actor": "supervisor", "payload": {}},
        {"seq": 2, "ts": "2026-11-16T10:00:01+00:00", "type": "task_finished", "actor": "supervisor", "payload": {}},
    ]
    _write_state(settings, "t-4", {"status": "finished", "outcome": "delivered"}, events)
    assert [e["seq"] for e in client.get("/api/v1/tasks/t-4/events?after=1", headers=VIEWER).json()] == [2]
    with client.stream("GET", "/api/v1/tasks/t-4/stream", headers=VIEWER) as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        body = "".join(response.iter_text())
    assert body.count('data: {"seq"') == 2 and body.rstrip().endswith("event: end\ndata: {}")
    with client.stream("GET", "/api/v1/tasks/t-4/stream", headers={**VIEWER, "Last-Event-ID": "1"}) as response:
        body = "".join(response.iter_text())
    assert body.count('data: {"seq"') == 1
    assert client.get("/api/v1/tasks/zz/stream", headers=VIEWER).status_code == 404


def test_artifacts_are_served_as_plain_text(env: Any) -> None:
    client, _engine, settings = env
    _write_state(settings, "t-5", {"status": "finished"})
    store = client.app.state.artifacts
    artifact_id = store.put("t-5", "pr.md", b"<script>alert(1)</script>", "pr_body")
    listed = client.get("/api/v1/tasks/t-5/artifacts", headers=VIEWER).json()
    assert listed[0]["id"] == artifact_id
    response = client.get(f"/api/v1/artifacts/{artifact_id}", headers=VIEWER)
    assert response.headers["content-type"].startswith("text/plain")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert client.get("/api/v1/artifacts/../../secrets", headers=VIEWER).status_code == 404
    assert client.get("/api/v1/artifacts/t-5/..%2F..%2Fsecrets", headers=VIEWER).status_code == 404


def test_repository_import_rules(env: Any, tmp_path: Path) -> None:
    client, _engine, settings = env
    outside = tmp_path / "outside"
    outside.mkdir()
    inside = tmp_path / "imports" / "svc"
    (inside / "pkg").mkdir(parents=True)
    (inside / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (inside / "pkg" / "__pycache__").mkdir()
    (inside / "pkg" / "__pycache__" / "x.pyc").write_bytes(b"junk")
    for source in [str(outside), "file:///etc", "ext::sh -c touch% /tmp/pwned", "-uevil", "ssh://host/repo.git"]:
        body = {"name": "svc", "source": source}
        assert client.post("/api/v1/repositories", json=body, headers=ADMIN).status_code == 422, source
    assert (
        client.post("/api/v1/repositories", json={"name": "../x", "source": str(inside)}, headers=ADMIN).status_code
        == 422
    )
    created = client.post("/api/v1/repositories", json={"name": "svc", "source": str(inside)}, headers=ADMIN)
    assert created.status_code == 201
    head = created.json()["head"]
    assert client.get("/api/v1/repositories", headers=VIEWER).json() == [{"name": "svc", "head": head}]
    files = Git(git_dir=settings.repos_dir / "svc.git").run("ls-tree", "-r", "--name-only", head).split()
    assert files == ["pkg/__init__.py"]
    again = client.post("/api/v1/repositories", json={"name": "svc", "source": str(inside)}, headers=ADMIN)
    assert again.status_code == 409


def test_metrics_health_and_dashboard(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    dist = settings.dashboard_dir
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>engineering-agents</html>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    app = create_app(settings, engine=FakeEngine(), read_model=FileReadModel(settings))
    with TestClient(app) as client:
        assert client.get("/readyz").json() == {"ready": True, "checks": {"store": "ok", "engine": "ok"}}
        client.get("/api/v1/tasks", headers=VIEWER)
        assert (
            'engineering_agents_api_requests_total{method="GET",route="/api/v1/tasks",status="200"}'
            in client.get("/metrics").text
        )
        assert client.get("/tasks/t-1").text == "<html>engineering-agents</html>"
        assert client.get("/assets/app.js").text == "console.log(1)"
        assert client.get("/api/v1/nothing", headers=VIEWER).status_code == 404
        assert "frame-ancestors 'none'" in client.get("/").headers["content-security-policy"]


def test_benchmarks_from_run_files(env: Any, tmp_path: Path) -> None:
    client, _engine, _unused = env
    runs = tmp_path / "runs"
    runs.mkdir()
    run = {"run_id": "bench-1", "config": {"mode": "oracle"}, "summary": {"resolved": 3, "unresolved": ["a"]}}
    (runs / "bench-1.json").write_text(json.dumps({**run, "finished_at": "x"}), encoding="utf-8")
    client.app.state.read_model.runs_dir = runs
    listed = client.get("/api/v1/benchmarks", headers=VIEWER).json()
    assert listed[0]["run_id"] == "bench-1" and listed[0]["summary"] == {"resolved": 3}
    assert client.get("/api/v1/benchmarks/bench-1", headers=VIEWER).json()["summary"]["resolved"] == 3
    assert client.get("/api/v1/benchmarks/..%2Fx", headers=VIEWER).status_code == 404


def test_private_metrics_are_not_served_on_the_api_port(tmp_path: Path) -> None:
    settings = _settings(tmp_path, api_metrics_public=False)
    dist = settings.dashboard_dir
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("<html>engineering-agents</html>", encoding="utf-8")
    app = create_app(settings, engine=FakeEngine(), read_model=FileReadModel(settings))
    with TestClient(app) as client:
        # found on the cluster: without this the dashboard fallback answered /metrics with index.html
        assert client.get("/metrics").status_code == 404
        assert client.get("/api").status_code == 404
        assert client.get("/tasks").text == "<html>engineering-agents</html>"


def test_a_task_the_engine_cannot_start_is_withdrawn(env: Any) -> None:
    client, engine, settings = env
    _repo(settings)

    async def down(spec: TaskSpecInput) -> str:
        raise ConnectionError("temporal unreachable")

    engine.start = down
    response = client.post("/api/v1/tasks", json=ISSUE, headers=OPERATOR)
    assert response.status_code == 503
    assert client.get("/api/v1/tasks", headers=VIEWER).json() == []  # no task stuck in "created"
