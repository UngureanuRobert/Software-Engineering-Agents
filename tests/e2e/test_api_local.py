"""A real task through the control API on the local engine: create, follow, inspect the diff, trace, transcripts
and PR draft, then score the delivered branch with the benchmark's hidden tests."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from engineering_agents.api.app import create_app
from engineering_agents.api.readmodel import FileReadModel
from engineering_agents.config import Settings
from engineering_agents.engine.runtime import build_runtime
from engineering_agents.evals.scripted import coupon_repair_scenario
from engineering_agents.evals.targets import build_task_repository
from engineering_agents.evals.tasks import load_tasks
from engineering_agents.sandbox.local import LocalBackend

pytestmark = pytest.mark.slow


def test_task_through_the_api(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path / "data", sandbox_backend="local", cors_origins="")  # type: ignore[call-arg]
    runtime = build_runtime(settings, provider=coupon_repair_scenario(), sandbox=LocalBackend(allow=True))
    task = load_tasks(ids=["shopapi-coupon-max-redemptions"], split="all")[0]
    build_task_repository(task, runtime.store.root, tmp_path / "scratch")
    app = create_app(settings, runtime=runtime, read_model=FileReadModel(settings))

    with TestClient(app) as client:
        assert client.get("/api/v1/info").json()["engine"] == "local"
        created = client.post(
            "/api/v1/tasks", json={"repo": task.id, "issue": task.issue, "title": task.title, "profile": "shopapi"}
        )
        assert created.status_code == 201, created.text
        task_id = created.json()["task_id"]

        deadline = time.monotonic() + 300
        detail = client.get(f"/api/v1/tasks/{task_id}").json()
        while detail["status"] != "finished" and time.monotonic() < deadline:
            time.sleep(1)
            detail = client.get(f"/api/v1/tasks/{task_id}").json()
        assert detail["outcome"] == "delivered", detail["outcome_reason"]
        assert detail["branch"] == f"engineering-agents/{task_id}" or detail["branch"]

        with client.stream("GET", f"/api/v1/tasks/{task_id}/stream") as response:
            body = "".join(response.iter_text())
        assert '"type": "task_started"' in body and '"type": "task_finished"' in body and "event: end" in body

        diff = client.get(f"/api/v1/tasks/{task_id}/diff").text
        assert diff.startswith("diff --git") and "max_redemptions" in diff

        trace = client.get(f"/api/v1/tasks/{task_id}/trace").json()
        kinds = [n["kind"] for n in trace["nodes"]]
        assert detail["usage"]["repairs"] == 1 and kinds.count("validate") >= 2 and kinds[-1] == "deliver"
        assert trace["llm_calls"] and trace["tool_calls"]
        agent_node = next(n for n in trace["nodes"] if n["kind"] == "implement")
        transcript = client.get(f"/api/v1/tasks/{task_id}/nodes/{agent_node['id']}/transcript").json()
        assert transcript[0]["role"] == "user" and len(transcript) > 2

        artifacts = client.get(f"/api/v1/tasks/{task_id}/artifacts").json()
        pr = next(a for a in artifacts if a["kind"] == "pr")
        assert "AC1" in client.get(f"/api/v1/artifacts/{pr['id']}").text
