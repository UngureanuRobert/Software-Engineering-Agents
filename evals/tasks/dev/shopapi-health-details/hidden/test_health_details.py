from __future__ import annotations

from pathlib import Path

from app.db import Database


def test_details_ok(client) -> None:
    response = client.get("/health/details")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": "1.8.0", "database": "ok"}


def test_details_never_leak_secrets(client, settings) -> None:
    text = client.get("/health/details").text
    assert settings.secret_key not in text
    assert "secret" not in text.lower()


def test_details_degraded(client, app, tmp_path: Path) -> None:
    app.state.db = Database(f"sqlite:///{tmp_path / 'missing-dir' / 'nope.db'}")
    response = client.get("/health/details")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "version": "1.8.0", "database": "unavailable"}


def test_plain_health_unchanged(client) -> None:
    assert client.get("/health").json() == {"status": "ok", "version": "1.8.0"}


def test_no_new_dependencies() -> None:
    root = Path(__file__).resolve().parents[2]
    requirements = (root / "requirements.txt").read_text()
    assert "toolbelt" not in requirements
