"""PostgreSQL stores against a real database (docker compose up -d engineering-agents-db).

Runs when ENGINEERING_AGENTS_TEST_DATABASE_URL is set, or when the compose database answers on localhost:5434."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from engineering_agents.config import Settings
from engineering_agents.llm.types import Message

pytestmark = pytest.mark.integration


def _dsn() -> str | None:
    dsn = os.environ.get("ENGINEERING_AGENTS_TEST_DATABASE_URL") or Settings().database_url
    try:
        import psycopg

        with psycopg.connect(dsn, connect_timeout=2):
            return dsn
    except Exception:  # noqa: BLE001 - any failure means "no database here"
        return None


@pytest.fixture(scope="module")
def store() -> Any:
    """A throwaway schema per run: the tests never touch the tables of the database they connect to."""
    dsn = _dsn()
    if dsn is None:
        pytest.skip(
            "no PostgreSQL (docker compose up -d engineering-agents-db, or set ENGINEERING_AGENTS_TEST_DATABASE_URL)"
        )
    import psycopg

    from engineering_agents.store.postgres import PostgresStore

    schema = f"engineering_agents_test_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {schema}".encode())
    separator = "&" if "?" in dsn else "?"
    pg = PostgresStore(f"{dsn}{separator}options=-csearch_path%3D{schema}", max_size=4)
    try:
        pg.migrate()
        yield pg
    finally:
        pg.close()
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(f"DROP SCHEMA {schema} CASCADE".encode())


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _event(seq: int, kind: str, **payload: Any) -> dict[str, Any]:
    return {"seq": seq, "ts": _now(), "type": kind, "actor": "supervisor", "payload": payload}


def _state(task_id: str, seq: int, status: str, **extra: Any) -> dict[str, Any]:
    state = {
        "spec": {"task_id": task_id, "repo": "shopapi", "issue": "fix the coupon", "mode": "graph", "title": "t"},
        "event_seq": seq,
        "status": status,
        "phase": "implement",
        "base_sha": "a" * 40,
        "usage": {"llm_calls": seq},
        "approvals": [],
    }
    state.update(extra)
    return state


def test_migrate_is_idempotent(store: Any) -> None:
    assert store.migrate() == []
    tables = {r["tablename"] for r in store.rows("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")}
    assert {"tasks", "task_events", "task_snapshots", "approvals", "transcripts", "tool_calls", "llm_calls"} <= tables


def test_record_projects_events_snapshot_and_approvals(store: Any) -> None:
    task_id = f"t-{uuid.uuid4().hex[:8]}"
    store.record(
        task_id, [_event(1, "task.created"), _event(2, "node.started", node="plan")], _state(task_id, 2, "running")
    )
    # replaying the same batch (an activity retry) and an older snapshot change nothing
    store.record(
        task_id, [_event(1, "task.created"), _event(2, "node.started", node="plan")], _state(task_id, 2, "running")
    )
    approval = {
        "id": "ap-1",
        "kind": "dependency_change",
        "subject": "ledgerfmt 2.0.0",
        "status": "pending",
        "requested_at": _now(),
    }
    store.record(
        task_id,
        [_event(3, "approval.requested", id="ap-1")],
        _state(task_id, 3, "awaiting_approval", approvals=[approval]),
    )
    store.record(task_id, [], _state(task_id, 1, "stale"))

    task = store.get_task(task_id)
    assert task["status"] == "awaiting_approval"
    assert task["state"]["event_seq"] == 3
    assert [e["seq"] for e in store.events(task_id)] == [1, 2, 3]
    assert [e["seq"] for e in store.events(task_id, after=2)] == [3]
    assert any(a["task_id"] == task_id for a in store.pending_approvals())

    decided = dict(approval, status="approved", decided_at=_now(), decided_by="alice", reason="ok")
    store.record(
        task_id,
        [_event(4, "approval.decided", id="ap-1")],
        _state(
            task_id,
            4,
            "succeeded",
            approvals=[decided],
            outcome="resolved",
            delivery={"branch": f"engineering-agents/{task_id}", "commit": "b" * 40},
            finished_at=_now(),
        ),
    )
    task = store.get_task(task_id)
    assert task["outcome"] == "resolved" and task["branch"] == f"engineering-agents/{task_id}"
    assert task["finished_at"] is not None
    assert not any(a["task_id"] == task_id for a in store.pending_approvals())
    assert any(t["task_id"] == task_id for t in store.list_tasks(status="succeeded", repo="shopapi"))


def test_transcripts_are_write_once(store: Any) -> None:
    transcripts = store.transcripts()
    tid = f"tr-{uuid.uuid4().hex[:8]}"
    first = Message(role="user", content="hello")
    assert transcripts.put(tid, 0, first) is True
    assert transcripts.put(tid, 0, Message(role="user", content="overwritten?")) is False
    transcripts.put(tid, 1, Message(role="assistant", content="hi", meta={"step": {"kind": "final"}}))
    loaded = transcripts.load(tid)
    assert [m.content for m in loaded] == ["hello", "hi"]
    assert transcripts.get(tid, 1).meta == {"step": {"kind": "final"}}
    assert transcripts.get(tid, 7) is None


def test_audit_is_idempotent_per_step(store: Any) -> None:
    audit = store.audit()
    task_id = f"t-{uuid.uuid4().hex[:8]}"
    tool = {
        "task_id": task_id,
        "node_id": "implement-1",
        "agent": "coder",
        "seq": 3,
        "tool": "edit_file",
        "arguments": {"path": "app/x.py", "blob": b"\x00".hex()},
        "ok": True,
        "denied": False,
        "tree_in": "c" * 40,
        "tree_out": "d" * 40,
        "duration_s": 0.01,
        "summary": "edited",
        "ts": _now(),
    }
    audit.tool_call(tool)
    audit.tool_call(tool)
    llm = {
        "task_id": task_id,
        "node_id": "implement-1",
        "agent": "coder",
        "seq": 3,
        "provider": "openai_compat",
        "model": "qwen3.5:27b",
        "input_tokens": 1200,
        "output_tokens": 300,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cost_usd": 0.0,
        "latency_s": 2.5,
        "tool_calls": ["edit_file"],
        "notes": [],
        "ts": _now(),
    }
    audit.llm_call(llm)
    audit.llm_call(llm)
    assert len(store.tool_calls(task_id)) == 1
    calls = store.llm_calls(task_id)
    assert len(calls) == 1 and calls[0]["tool_calls"] == ["edit_file"]


def test_repositories_and_benchmarks(store: Any) -> None:
    name = f"repo-{uuid.uuid4().hex[:6]}"
    store.add_repository(name, "targets/shopapi", "e" * 40)
    store.add_repository(name, "targets/shopapi", "f" * 40)
    assert [r["head"] for r in store.repositories() if r["name"] == name] == ["f" * 40]

    run_id = f"run-{uuid.uuid4().hex[:6]}"
    store.save_benchmark({"run_id": run_id, "config": {"mode": "oracle"}}, "running")
    store.save_benchmark(
        {"run_id": run_id, "config": {"mode": "oracle"}, "summary": {"resolved": 6}, "finished_at": _now()}, "finished"
    )
    run = store.benchmark(run_id)
    assert run["status"] == "finished" and run["summary"] == {"resolved": 6}
    assert any(b["run_id"] == run_id for b in store.benchmarks())


def test_discard_only_removes_tasks_that_never_started(store: Any) -> None:
    from engineering_agents.api.readmodel import PostgresReadModel

    model = PostgresReadModel.__new__(PostgresReadModel)
    model.pg = store
    never = f"t-{uuid.uuid4().hex[:8]}"
    store.create_task({"task_id": never, "repo": "shopapi", "issue": "x" * 20}, created_by="op", workflow_id="w")
    model.discard(never)
    assert store.get_task(never) is None
    started = f"t-{uuid.uuid4().hex[:8]}"
    store.create_task({"task_id": started, "repo": "shopapi", "issue": "x" * 20}, created_by="op", workflow_id="w")
    store.record(started, [_event(1, "task_started")], None)
    model.discard(started)
    assert store.get_task(started) is not None
