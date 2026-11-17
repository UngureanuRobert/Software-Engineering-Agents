"""What the API reads: the task projection (summaries, snapshots, events), approvals, the audit trail, transcripts,
repositories and benchmark runs. PostgreSQL in deployments; the files the local engine writes in development."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from engineering_agents.config import Settings
from engineering_agents.evals.runner import RUNS_DIR
from engineering_agents.llm.types import Message
from engineering_agents.store.files import FileTranscriptStore

RUN_ID = re.compile(r"^[A-Za-z0-9._-]{1,160}$")
SUMMARY_FIELDS = (
    "task_id",
    "repo",
    "title",
    "mode",
    "status",
    "phase",
    "outcome",
    "outcome_reason",
    "branch",
    "usage",
    "created_by",
    "created_at",
    "updated_at",
    "finished_at",
)


class ReadModel(Protocol):
    def ping(self) -> None: ...
    def close(self) -> None: ...
    def create(self, spec: dict[str, Any], *, created_by: str, workflow_id: str) -> None: ...
    def discard(self, task_id: str) -> None: ...
    def list_tasks(self, *, status: str | None, repo: str | None, limit: int, offset: int) -> list[dict[str, Any]]: ...
    def get_task(self, task_id: str) -> dict[str, Any] | None: ...
    def status(self, task_id: str) -> str | None: ...
    def events(self, task_id: str, *, after: int, limit: int) -> list[dict[str, Any]]: ...
    def pending_approvals(self) -> list[dict[str, Any]]: ...
    def tool_calls(self, task_id: str) -> list[dict[str, Any]]: ...
    def llm_calls(self, task_id: str) -> list[dict[str, Any]]: ...
    def transcript(self, transcript_id: str) -> list[Message]: ...
    def add_repository(self, name: str, source: str, head: str) -> None: ...
    def benchmarks(self) -> list[dict[str, Any]]: ...
    def benchmark(self, run_id: str) -> dict[str, Any] | None: ...


def _summary(meta: dict[str, Any], state: dict[str, Any] | None) -> dict[str, Any]:
    spec = (state or {}).get("spec") or meta.get("spec") or {}
    delivery = (state or {}).get("delivery") or {}
    out = {
        "task_id": spec.get("task_id", meta.get("task_id")),
        "repo": spec.get("repo", ""),
        "title": spec.get("title", ""),
        "mode": spec.get("mode", ""),
        "status": (state or {}).get("status", "created"),
        "phase": (state or {}).get("phase"),
        "outcome": (state or {}).get("outcome"),
        "outcome_reason": (state or {}).get("outcome_reason", ""),
        "branch": delivery.get("branch"),
        "usage": (state or {}).get("usage", {}),
        "created_by": meta.get("created_by", ""),
        "created_at": meta.get("created_at") or (state or {}).get("started_at"),
        "updated_at": meta.get("updated_at"),
        "finished_at": (state or {}).get("finished_at"),
    }
    return out


class FileReadModel:
    """Reads what FileEventSink, AuditLog and FileTranscriptStore write under the data directory."""

    def __init__(self, settings: Settings) -> None:
        self.root = settings.data_dir / "events"
        self.audit_dir = settings.data_dir / "audit"
        self.transcripts = FileTranscriptStore(settings.data_dir / "transcripts")
        self.runs_dir = RUNS_DIR

    def ping(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)

    def close(self) -> None:
        return None

    def _dir(self, task_id: str) -> Path:
        return self.root / "".join(c if c.isalnum() or c in "-_." else "_" for c in task_id)

    @staticmethod
    def _json(path: Path) -> dict[str, Any] | None:
        try:
            data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
            return data
        except (OSError, ValueError):
            return None

    def create(self, spec: dict[str, Any], *, created_by: str, workflow_id: str) -> None:
        directory = self._dir(spec["task_id"])
        directory.mkdir(parents=True, exist_ok=True)
        meta = {
            "task_id": spec["task_id"],
            "spec": spec,
            "created_by": created_by,
            "workflow_id": workflow_id,
            "created_at": datetime.now(UTC).isoformat(),
        }
        (directory / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

    def discard(self, task_id: str) -> None:
        directory = self._dir(task_id)
        if not (directory / "state.json").exists():  # only a task that never started
            (directory / "meta.json").unlink(missing_ok=True)
            try:
                directory.rmdir()
            except OSError:
                pass

    def _load(self, directory: Path) -> dict[str, Any] | None:
        meta = self._json(directory / "meta.json") or {}
        state = self._json(directory / "state.json")
        if not meta and state is None:
            return None
        summary = _summary(meta, state)
        summary["updated_at"] = datetime.fromtimestamp(
            max((p.stat().st_mtime for p in directory.iterdir()), default=0.0), UTC
        ).isoformat()
        summary["state"] = state
        return summary

    def list_tasks(self, *, status: str | None, repo: str | None, limit: int, offset: int) -> list[dict[str, Any]]:
        if not self.root.exists():
            return []
        found = []
        for directory in self.root.iterdir():
            if not directory.is_dir():
                continue
            item = self._load(directory)
            if item is None or (status and item["status"] != status) or (repo and item["repo"] != repo):
                continue
            item.pop("state", None)
            found.append(item)
        found.sort(key=lambda t: str(t.get("created_at") or ""), reverse=True)
        return found[offset : offset + limit]

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        directory = self._dir(task_id)
        return self._load(directory) if directory.is_dir() else None

    def status(self, task_id: str) -> str | None:
        state = self._json(self._dir(task_id) / "state.json")
        if state is not None:
            return str(state.get("status", "created"))
        return "created" if (self._dir(task_id) / "meta.json").exists() else None

    def events(self, task_id: str, *, after: int, limit: int) -> list[dict[str, Any]]:
        log = self._dir(task_id) / "events.jsonl"
        if not log.exists():
            return []
        out = []
        for line in log.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            if event["seq"] > after:
                out.append(event)
                if len(out) >= limit:
                    break
        return out

    def pending_approvals(self) -> list[dict[str, Any]]:
        pending: list[dict[str, Any]] = []
        if not self.root.exists():
            return pending
        for directory in self.root.iterdir():
            state = self._json(directory / "state.json") if directory.is_dir() else None
            if state is None:
                continue
            for approval in state.get("approvals", []):
                if approval.get("status") == "pending":
                    pending.append({"task_id": state["spec"]["task_id"], "approval_id": approval["id"], **approval})
        return sorted(pending, key=lambda a: str(a.get("requested_at") or ""))

    def _audit(self, name: str, task_id: str) -> list[dict[str, Any]]:
        path = self.audit_dir / name
        if not path.exists():
            return []
        rows = []
        for line in path.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            if record.get("task_id") == task_id:
                rows.append(record)
        unique = {(r["node_id"], r["seq"]): r for r in rows}  # an activity retry may have logged twice
        return [unique[k] for k in sorted(unique)]

    def tool_calls(self, task_id: str) -> list[dict[str, Any]]:
        return self._audit("tool_calls.jsonl", task_id)

    def llm_calls(self, task_id: str) -> list[dict[str, Any]]:
        return self._audit("llm_calls.jsonl", task_id)

    def transcript(self, transcript_id: str) -> list[Message]:
        return self.transcripts.load(transcript_id)

    def add_repository(self, name: str, source: str, head: str) -> None:
        return None  # the repository store itself is the registry

    def benchmarks(self) -> list[dict[str, Any]]:
        runs = []
        for path in sorted(self.runs_dir.glob("*.json"), reverse=True) if self.runs_dir.exists() else []:
            data = self._json(path)
            if data and "run_id" in data:
                runs.append(
                    {
                        "run_id": data["run_id"],
                        "config": data.get("config", {}),
                        "summary": {k: v for k, v in data.get("summary", {}).items() if k != "unresolved"},
                        "status": "finished" if data.get("finished_at") else "running",
                        "started_at": data.get("started_at"),
                        "finished_at": data.get("finished_at"),
                    }
                )
        return runs

    def benchmark(self, run_id: str) -> dict[str, Any] | None:
        if not RUN_ID.match(run_id):
            return None
        return self._json(self.runs_dir / f"{run_id}.json")


class PostgresReadModel:
    def __init__(self, settings: Settings) -> None:
        from engineering_agents.store.postgres import PostgresStore

        self.pg = PostgresStore(settings.database_url, max_size=8)
        self._transcripts = self.pg.transcripts()

    def ping(self) -> None:
        self.pg.row("SELECT 1 AS ok")

    def close(self) -> None:
        self.pg.close()

    def create(self, spec: dict[str, Any], *, created_by: str, workflow_id: str) -> None:
        self.pg.create_task(spec, created_by=created_by, workflow_id=workflow_id)

    def discard(self, task_id: str) -> None:
        with self.pg.tx() as conn:  # only a task that never started (no events)
            conn.execute(
                "DELETE FROM tasks WHERE task_id = %s AND status = 'created' "
                "AND NOT EXISTS (SELECT 1 FROM task_events WHERE task_id = %s)",
                (task_id, task_id),
            )

    def list_tasks(self, *, status: str | None, repo: str | None, limit: int, offset: int) -> list[dict[str, Any]]:
        return [
            {k: row.get(k) for k in SUMMARY_FIELDS}
            for row in self.pg.list_tasks(status=status, repo=repo, limit=limit, offset=offset)
        ]

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        row = self.pg.get_task(task_id)
        if row is None:
            return None
        out = {k: row.get(k) for k in SUMMARY_FIELDS}
        out["state"] = row.get("state")
        return out

    def status(self, task_id: str) -> str | None:
        row = self.pg.row("SELECT status FROM tasks WHERE task_id = %s", (task_id,))
        return str(row["status"]) if row else None

    def events(self, task_id: str, *, after: int, limit: int) -> list[dict[str, Any]]:
        return self.pg.events(task_id, after=after, limit=limit)

    def pending_approvals(self) -> list[dict[str, Any]]:
        return self.pg.pending_approvals()

    def tool_calls(self, task_id: str) -> list[dict[str, Any]]:
        return self.pg.tool_calls(task_id)

    def llm_calls(self, task_id: str) -> list[dict[str, Any]]:
        return self.pg.llm_calls(task_id)

    def transcript(self, transcript_id: str) -> list[Message]:
        return self._transcripts.load(transcript_id)

    def add_repository(self, name: str, source: str, head: str) -> None:
        self.pg.add_repository(name, source, head)

    def benchmarks(self) -> list[dict[str, Any]]:
        return self.pg.benchmarks()

    def benchmark(self, run_id: str) -> dict[str, Any] | None:
        return self.pg.benchmark(run_id)


def make_read_model(settings: Settings) -> ReadModel:
    return PostgresReadModel(settings) if settings.store == "postgres" else FileReadModel(settings)
