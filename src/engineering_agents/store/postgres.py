"""PostgreSQL implementation of the stores: task projection (events + snapshot in one transaction), transcripts,
audit of tool and model calls, approvals, repositories and benchmark runs."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import resources
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from engineering_agents.llm.types import Message


def clean(value: Any) -> Any:
    """Without NUL characters, which PostgreSQL refuses in text and jsonb (binary output of a tool, for example)."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {clean(k): clean(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [clean(v) for v in value]
    return value


class PostgresStore:
    def __init__(self, dsn: str, *, min_size: int = 1, max_size: int = 10) -> None:
        self.dsn = dsn
        self.pool = ConnectionPool(dsn, min_size=min_size, max_size=max_size, open=True)

    def close(self) -> None:
        self.pool.close()

    def rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql.encode(), params)
            return cur.fetchall()

    def row(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        found = self.rows(sql, params)
        return found[0] if found else None

    @contextmanager
    def tx(self) -> Iterator[psycopg.Connection[Any]]:
        with self.pool.connection() as conn, conn.transaction():
            yield conn

    # ---- migrations ----------------------------------------------------------------------------------------------

    def migrate(self) -> list[str]:
        applied: list[str] = []
        files = sorted(
            (p for p in resources.files("engineering_agents.store.migrations").iterdir() if p.name.endswith(".sql")),
            key=lambda p: p.name,
        )
        with self.tx() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(424242)")  # first: concurrent CREATE TABLE can fail
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
            )
            done = {r[0] for r in conn.execute("SELECT version FROM schema_migrations").fetchall()}
            for path in files:
                if path.name in done:
                    continue
                conn.execute(path.read_text(encoding="utf-8").encode())
                conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (path.name,))
                applied.append(path.name)
        return applied

    # ---- tasks ---------------------------------------------------------------------------------------------------

    def create_task(self, spec: dict[str, Any], *, created_by: str = "", workflow_id: str = "") -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO tasks (task_id, repo, base_ref, title, issue, mode, spec, created_by, workflow_id) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (task_id) DO NOTHING",
                (
                    spec["task_id"],
                    spec["repo"],
                    spec.get("base_ref", "main"),
                    spec.get("title", ""),
                    spec["issue"],
                    spec.get("mode", "graph"),
                    Jsonb(spec),
                    created_by,
                    workflow_id,
                ),
            )

    def record(self, task_id: str, events: list[dict[str, Any]], state: dict[str, Any] | None) -> None:
        """Project a batch of events and the state after them, atomically and idempotently."""
        events, state = clean(events), clean(state)
        with self.tx() as conn:
            if state is not None:
                spec = state["spec"]
                conn.execute(
                    "INSERT INTO tasks (task_id, repo, base_ref, title, issue, mode, spec) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (task_id) DO NOTHING",
                    (
                        task_id,
                        spec["repo"],
                        spec.get("base_ref", "main"),
                        spec.get("title", ""),
                        spec["issue"],
                        spec.get("mode", "graph"),
                        Jsonb(spec),
                    ),
                )
            for event in events:
                conn.execute(
                    "INSERT INTO task_events (task_id, seq, ts, type, actor, payload) VALUES (%s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (task_id, seq) DO NOTHING",
                    (task_id, event["seq"], event["ts"], event["type"], event["actor"], Jsonb(event["payload"])),
                )
            if state is None:
                return
            seq = int(state.get("event_seq", 0))
            snapshot = conn.execute(
                "INSERT INTO task_snapshots (task_id, seq, state, updated_at) VALUES (%s, %s, %s, now()) "
                "ON CONFLICT (task_id) DO UPDATE SET seq = EXCLUDED.seq, state = EXCLUDED.state, updated_at = now() "
                "WHERE task_snapshots.seq <= EXCLUDED.seq",
                (task_id, seq, Jsonb(state)),
            )
            if snapshot.rowcount == 0:
                return  # an older state delivered late (activity retry): the projection already has a newer one
            delivery = state.get("delivery") or {}
            conn.execute(
                "UPDATE tasks SET status = %s, phase = %s, outcome = %s, outcome_reason = %s, base_sha = %s, "
                "head = %s, branch = %s, delivered_commit = %s, usage = %s, updated_at = now(), "
                "finished_at = %s WHERE task_id = %s",
                (
                    state.get("status"),
                    state.get("phase"),
                    state.get("outcome"),
                    state.get("outcome_reason"),
                    state.get("base_sha"),
                    state.get("head"),
                    delivery.get("branch"),
                    delivery.get("commit"),
                    Jsonb(state.get("usage", {})),
                    state.get("finished_at"),
                    task_id,
                ),
            )
            for a in state.get("approvals", []):
                conn.execute(
                    "INSERT INTO approvals (task_id, approval_id, kind, subject, details, status, requested_at, "
                    "decided_at, decided_by, reason) VALUES (%s, %s, %s, %s, %s, %s, coalesce(%s, now()), %s, %s, %s) "
                    "ON CONFLICT (task_id, approval_id) DO UPDATE SET status = EXCLUDED.status, "
                    "decided_at = EXCLUDED.decided_at, decided_by = EXCLUDED.decided_by, reason = EXCLUDED.reason",
                    (
                        task_id,
                        a["id"],
                        a["kind"],
                        a.get("subject", ""),
                        a.get("details", ""),
                        a["status"],
                        a.get("requested_at"),
                        a.get("decided_at"),
                        a.get("decided_by", ""),
                        a.get("reason", ""),
                    ),
                )

    def list_tasks(
        self, *, status: str | None = None, repo: str | None = None, limit: int = 50, offset: int = 0
    ) -> list[dict[str, Any]]:
        clauses, params = [], []
        if status:
            clauses.append("status = %s")
            params.append(status)
        if repo:
            clauses.append("repo = %s")
            params.append(repo)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return self.rows(
            f"SELECT task_id, repo, title, mode, status, phase, outcome, outcome_reason, branch, usage, created_by, "  # noqa: S608
            f"created_at, updated_at, finished_at FROM tasks {where} ORDER BY created_at DESC LIMIT %s OFFSET %s",
            (*params, limit, offset),
        )

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        row = self.row("SELECT * FROM tasks WHERE task_id = %s", (task_id,))
        if row is None:
            return None
        snap = self.row("SELECT state FROM task_snapshots WHERE task_id = %s", (task_id,))
        row["state"] = snap["state"] if snap else None
        return row

    def events(self, task_id: str, *, after: int = 0, limit: int = 500) -> list[dict[str, Any]]:
        return self.rows(
            "SELECT seq, ts, type, actor, payload FROM task_events WHERE task_id = %s AND seq > %s "
            "ORDER BY seq LIMIT %s",
            (task_id, after, limit),
        )

    def pending_approvals(self) -> list[dict[str, Any]]:
        return self.rows("SELECT * FROM approvals WHERE status = 'pending' ORDER BY requested_at")

    def tool_calls(self, task_id: str) -> list[dict[str, Any]]:
        return self.rows(
            "SELECT node_id, agent, seq, tool, arguments, ok, denied, tree_in, tree_out, duration_s, summary, ts "
            "FROM tool_calls WHERE task_id = %s ORDER BY node_id, seq",
            (task_id,),
        )

    def llm_calls(self, task_id: str) -> list[dict[str, Any]]:
        return self.rows(
            "SELECT node_id, agent, seq, provider, model, input_tokens, output_tokens, cache_read_tokens, "
            "cost_usd, latency_s, tool_calls, notes, ts FROM llm_calls WHERE task_id = %s ORDER BY node_id, seq",
            (task_id,),
        )

    # ---- repositories / benchmarks -------------------------------------------------------------------------------

    def add_repository(self, name: str, source: str, head: str) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO repositories (name, source, head) VALUES (%s, %s, %s) "
                "ON CONFLICT (name) DO UPDATE SET source = EXCLUDED.source, head = EXCLUDED.head",
                (name, source, head),
            )

    def repositories(self) -> list[dict[str, Any]]:
        return self.rows("SELECT * FROM repositories ORDER BY name")

    def save_benchmark(self, run: dict[str, Any], status: str) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO benchmark_runs (run_id, config, summary, results, status, finished_at) "
                "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (run_id) DO UPDATE SET summary = EXCLUDED.summary, "
                "results = EXCLUDED.results, status = EXCLUDED.status, finished_at = EXCLUDED.finished_at",
                (
                    run["run_id"],
                    Jsonb(run["config"]),
                    Jsonb(run.get("summary", {})),
                    Jsonb(run.get("results", [])),
                    status,
                    run.get("finished_at"),
                ),
            )

    def benchmarks(self) -> list[dict[str, Any]]:
        return self.rows(
            "SELECT run_id, config, summary, status, started_at, finished_at FROM benchmark_runs "
            "ORDER BY started_at DESC"
        )

    def benchmark(self, run_id: str) -> dict[str, Any] | None:
        return self.row("SELECT * FROM benchmark_runs WHERE run_id = %s", (run_id,))

    # ---- adapters for the runtime --------------------------------------------------------------------------------

    def transcripts(self) -> PostgresTranscripts:
        return PostgresTranscripts(self)

    def audit(self) -> PostgresAudit:
        return PostgresAudit(self)


class PostgresTranscripts:
    def __init__(self, store: PostgresStore) -> None:
        self.store = store

    def put(self, transcript_id: str, seq: int, message: Message) -> bool:
        with self.store.tx() as conn:
            cur = conn.execute(
                "INSERT INTO transcripts (transcript_id, seq, message) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                (transcript_id, seq, Jsonb(clean(message.model_dump(mode="json")))),
            )
            return cur.rowcount == 1

    def get(self, transcript_id: str, seq: int) -> Message | None:
        row = self.store.row(
            "SELECT message FROM transcripts WHERE transcript_id = %s AND seq = %s", (transcript_id, seq)
        )
        return Message.model_validate(row["message"]) if row else None

    def load(self, transcript_id: str) -> list[Message]:
        rows = self.store.rows(
            "SELECT message FROM transcripts WHERE transcript_id = %s ORDER BY seq", (transcript_id,)
        )
        return [Message.model_validate(r["message"]) for r in rows]


class PostgresAudit:
    """Same interface as engineering_agents.engine.runtime.AuditLog."""

    def __init__(self, store: PostgresStore) -> None:
        self.store = store

    def tool_call(self, r: dict[str, Any]) -> None:
        r = clean(r)
        with self.store.tx() as conn:
            conn.execute(
                "INSERT INTO tool_calls (task_id, node_id, agent, seq, tool, arguments, ok, denied, tree_in, tree_out, "
                "duration_s, summary, ts) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (task_id, node_id, seq) DO NOTHING",
                (
                    r["task_id"],
                    r["node_id"],
                    r["agent"],
                    r["seq"],
                    r["tool"],
                    Jsonb(json.loads(json.dumps(r["arguments"], default=str))),
                    r["ok"],
                    r["denied"],
                    r["tree_in"],
                    r["tree_out"],
                    r["duration_s"],
                    r["summary"],
                    r["ts"],
                ),
            )

    def llm_call(self, r: dict[str, Any]) -> None:
        r = clean(r)
        with self.store.tx() as conn:
            conn.execute(
                "INSERT INTO llm_calls (task_id, node_id, agent, seq, provider, model, input_tokens, output_tokens, "
                "cache_read_tokens, cache_write_tokens, cost_usd, latency_s, tool_calls, notes, ts) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (task_id, node_id, seq) DO NOTHING",
                (
                    r["task_id"],
                    r["node_id"],
                    r["agent"],
                    r["seq"],
                    r["provider"],
                    r["model"],
                    r["input_tokens"],
                    r["output_tokens"],
                    r["cache_read_tokens"],
                    r["cache_write_tokens"],
                    r["cost_usd"],
                    r["latency_s"],
                    Jsonb(r["tool_calls"]),
                    Jsonb(r["notes"]),
                    r["ts"],
                ),
            )
