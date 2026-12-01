"""File-backed stores: transcripts (claim-check for conversations), artifacts and the event projection.

Used by the local engine and by single-host deployments (a shared volume). ``engineering_agents.store.postgres``
implements the same interfaces on PostgreSQL for the API and multi-worker deployments.
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any, Protocol

from engineering_agents.llm.types import Message


class TranscriptStore(Protocol):
    def put(self, transcript_id: str, seq: int, message: Message) -> bool: ...

    def get(self, transcript_id: str, seq: int) -> Message | None: ...

    def load(self, transcript_id: str) -> list[Message]: ...


class ArtifactStore(Protocol):
    def put(self, task_id: str, name: str, data: bytes, kind: str) -> str: ...

    def get(self, artifact_id: str) -> bytes: ...

    def list(self, task_id: str) -> list[dict[str, Any]]: ...


class EventSink(Protocol):
    def record(self, task_id: str, events: list[dict[str, Any]], state: dict[str, Any] | None) -> None: ...


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in name)


class FileTranscriptStore:
    """One JSON file per message: put() is idempotent and concurrent writers never interleave."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _dir(self, transcript_id: str) -> Path:
        return self.root / "/".join(_safe(p) for p in transcript_id.split("/"))

    def put(self, transcript_id: str, seq: int, message: Message) -> bool:
        directory = self._dir(transcript_id)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{seq:05d}.json"
        if path.exists():
            return False
        tmp = path.with_suffix(".tmp")
        tmp.write_text(message.model_dump_json(), encoding="utf-8")
        tmp.replace(path)
        return True

    def get(self, transcript_id: str, seq: int) -> Message | None:
        path = self._dir(transcript_id) / f"{seq:05d}.json"
        return Message.model_validate_json(path.read_text(encoding="utf-8")) if path.exists() else None

    def load(self, transcript_id: str) -> list[Message]:
        directory = self._dir(transcript_id)
        if not directory.exists():
            return []
        return [Message.model_validate_json(p.read_text(encoding="utf-8")) for p in sorted(directory.glob("*.json"))]


class FileArtifactStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def put(self, task_id: str, name: str, data: bytes, kind: str) -> str:
        digest = hashlib.sha256(data).hexdigest()[:16]
        artifact_id = f"{_safe(task_id)}/{digest}-{_safe(name)}"
        path = self.root / artifact_id
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(data)
            meta = {"id": artifact_id, "name": name, "kind": kind, "size": len(data), "sha256": digest}
            (path.parent / f"{path.name}.meta.json").write_text(json.dumps(meta), encoding="utf-8")
        return artifact_id

    def get(self, artifact_id: str) -> bytes:
        path = (self.root / artifact_id).resolve()
        if not path.is_relative_to(self.root.resolve()) or not path.is_file():
            raise FileNotFoundError(artifact_id)
        return path.read_bytes()

    def list(self, task_id: str) -> list[dict[str, Any]]:
        directory = self.root / _safe(task_id)
        if not directory.exists():
            return []
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(directory.glob("*.meta.json"))]


class FileEventSink:
    """Events as JSON lines plus the latest state snapshot, per task; idempotent on (task, seq)."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._lock = threading.Lock()
        self.latest: dict[str, dict[str, Any]] = {}

    def record(self, task_id: str, events: list[dict[str, Any]], state: dict[str, Any] | None) -> None:
        directory = self.root / _safe(task_id)
        directory.mkdir(parents=True, exist_ok=True)
        with self._lock:
            log = directory / "events.jsonl"
            last = 0
            if log.exists():
                lines = log.read_text(encoding="utf-8").splitlines()
                if lines:
                    last = json.loads(lines[-1])["seq"]
            with log.open("a", encoding="utf-8") as fh:
                for event in events:
                    if event["seq"] > last:
                        fh.write(json.dumps(event) + "\n")
            if state is not None:
                self.latest[task_id] = state
                (directory / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def events(self, task_id: str) -> list[dict[str, Any]]:
        log = self.root / _safe(task_id) / "events.jsonl"
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


class MemoryEventSink:
    def __init__(self) -> None:
        self.events: dict[str, list[dict[str, Any]]] = {}
        self.states: dict[str, dict[str, Any]] = {}

    def record(self, task_id: str, events: list[dict[str, Any]], state: dict[str, Any] | None) -> None:
        seen = {e["seq"] for e in self.events.setdefault(task_id, [])}
        self.events[task_id].extend(e for e in events if e["seq"] not in seen)
        if state is not None:
            self.states[task_id] = state
