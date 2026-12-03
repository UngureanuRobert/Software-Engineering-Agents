from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

ROOT = Path(__file__).resolve().parents[2]


def me(client, headers, customer) -> dict:
    response = client.get(f"/users/{customer.id}", headers=headers)
    assert response.status_code == 200
    return response.json()


def test_no_phone_by_default(client, auth_headers, customer) -> None:
    assert me(client, auth_headers, customer)["phone"] is None


def test_set_keep_and_remove(client, auth_headers, customer) -> None:
    response = client.patch("/users/me", headers=auth_headers, json={"phone": "+491701234567"})
    assert response.status_code == 200 and response.json()["phone"] == "+491701234567"
    assert me(client, auth_headers, customer)["phone"] == "+491701234567"
    renamed = client.patch("/users/me", headers=auth_headers, json={"full_name": "Alice P."})
    assert renamed.json()["phone"] == "+491701234567"
    removed = client.patch("/users/me", headers=auth_headers, json={"phone": None})
    assert removed.status_code == 200 and removed.json()["phone"] is None


@pytest.mark.parametrize("phone", ["0712345678", "+0712345678", "+40 712 345", "+1234567", "+1234567890123456", "+4071234567a"])
def test_invalid_numbers_are_rejected(client, auth_headers, customer, phone: str) -> None:
    assert client.patch("/users/me", headers=auth_headers, json={"phone": phone}).status_code == 422
    assert me(client, auth_headers, customer)["phone"] is None


@pytest.mark.parametrize("phone", ["+12345678", "+123456789012345"])
def test_the_shortest_and_longest_numbers_are_accepted(client, auth_headers, phone: str) -> None:
    assert client.patch("/users/me", headers=auth_headers, json={"phone": phone}).status_code == 200


def config(url: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def test_migration(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("SHOP_DATABASE_URL", raising=False)
    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = config(url)
    script = ScriptDirectory.from_config(cfg)
    assert script.get_current_head() == "0003"
    assert script.get_revision("0003").down_revision == "0002"
    command.upgrade(cfg, "head")
    columns = {c["name"]: c for c in inspect(create_engine(url)).get_columns("users")}
    assert "phone" in columns and columns["phone"]["nullable"] is True
    command.downgrade(cfg, "0002")
    assert "phone" not in {c["name"] for c in inspect(create_engine(url)).get_columns("users")}
