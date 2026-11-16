"""Everything the activities need, built once per worker process."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from engineering_agents.config import Settings
from engineering_agents.llm.types import Provider
from engineering_agents.repo.store import RepoStore, WorkspaceManager
from engineering_agents.sandbox.base import SandboxBackend
from engineering_agents.store.files import ArtifactStore, EventSink, TranscriptStore


class AuditSink(Protocol):
    def tool_call(self, record: dict[str, Any]) -> None: ...

    def llm_call(self, record: dict[str, Any]) -> None: ...


class AuditLog:
    """Tool calls and LLM calls, one JSON line each (PostgreSQL replaces this in deployments)."""

    def __init__(self, root: Path | None) -> None:
        self.root = root
        self._lock = threading.Lock()
        self.tool_calls: list[dict[str, Any]] = []
        self.llm_calls: list[dict[str, Any]] = []

    def _write(self, name: str, record: dict[str, Any]) -> None:
        if self.root is None:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        with self._lock, (self.root / name).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, default=str) + "\n")

    def tool_call(self, record: dict[str, Any]) -> None:
        self.tool_calls.append(record)
        self._write("tool_calls.jsonl", record)

    def llm_call(self, record: dict[str, Any]) -> None:
        self.llm_calls.append(record)
        self._write("llm_calls.jsonl", record)


@dataclass
class Runtime:
    settings: Settings
    store: RepoStore
    workspaces: WorkspaceManager
    sandbox: SandboxBackend | None
    provider: Provider
    transcripts: TranscriptStore
    artifacts: ArtifactStore
    events: EventSink
    audit: AuditSink
    wheelhouse: dict[str, list[str]] = field(default_factory=dict)
    github: Any = None


def build_runtime(
    settings: Settings,
    *,
    provider: Provider | None = None,
    sandbox: SandboxBackend | None = None,
    events: EventSink | None = None,
    use_postgres: bool = False,
    with_sandbox: bool = True,
) -> Runtime:
    from engineering_agents.llm.factory import make_provider
    from engineering_agents.sandbox.factory import make_backend
    from engineering_agents.sandbox.wheelhouse import available_packages
    from engineering_agents.store.files import FileArtifactStore, FileEventSink, FileTranscriptStore

    data = settings.data_dir
    store = RepoStore(settings.repos_dir)
    transcripts: TranscriptStore
    audit: AuditSink = AuditLog(data / "audit")
    if use_postgres:
        from engineering_agents.store.postgres import PostgresStore

        pg = PostgresStore(settings.database_url)
        transcripts = pg.transcripts()
        events = events or pg
        audit = pg.audit()
    else:
        transcripts = FileTranscriptStore(data / "transcripts")
    from engineering_agents.observability.sandbox import InstrumentedSandbox

    if sandbox is None and with_sandbox:
        sandbox = make_backend(settings)
    return Runtime(
        settings=settings,
        store=store,
        workspaces=WorkspaceManager(store, settings.workspaces_dir),
        sandbox=InstrumentedSandbox(sandbox) if sandbox is not None else None,
        provider=provider or make_provider(settings),
        transcripts=transcripts,
        artifacts=FileArtifactStore(settings.artifacts_dir),
        events=events or FileEventSink(data / "events"),
        audit=audit,
        wheelhouse=available_packages(),
    )
