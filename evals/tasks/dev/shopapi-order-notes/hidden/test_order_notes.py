from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

ROOT = Path(__file__).resolve().parents[2]


def order(client, headers, product_id: int, **extra):
    payload = {"items": [{"product_id": product_id, "quantity": 1}], **extra}
    return client.post("/orders", json=payload, headers=headers)


def test_notes_round_trip(client, auth_headers, make_product) -> None:
    product = make_product(stock=10)
    created = order(client, auth_headers, product.id, notes="Leave it with the neighbour")
    assert created.status_code == 201
    assert created.json()["notes"] == "Leave it with the neighbour"
    fetched = client.get(f"/orders/{created.json()['id']}", headers=auth_headers).json()
    assert fetched["notes"] == "Leave it with the neighbour"
    listed = client.get("/orders", headers=auth_headers).json()["items"][0]
    assert listed["notes"] == "Leave it with the neighbour"


def test_notes_are_optional(client, auth_headers, make_product) -> None:
    created = order(client, auth_headers, make_product().id)
    assert created.status_code == 201
    assert created.json()["notes"] is None


def test_notes_length_limit(client, auth_headers, make_product) -> None:
    product = make_product(stock=10)
    assert order(client, auth_headers, product.id, notes="x" * 500).status_code == 201
    assert order(client, auth_headers, product.id, notes="x" * 501).status_code == 422


def config(url: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def test_migration_0003(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("SHOP_DATABASE_URL", raising=False)
    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = config(url)
    script = ScriptDirectory.from_config(cfg)
    assert script.get_current_head() == "0003"
    assert script.get_revision("0003").down_revision == "0002"
    command.upgrade(cfg, "head")
    columns = {c["name"]: c for c in inspect(create_engine(url)).get_columns("orders")}
    assert columns["notes"]["nullable"] is True
    command.downgrade(cfg, "0002")
    assert "notes" not in {c["name"] for c in inspect(create_engine(url)).get_columns("orders")}
    command.upgrade(cfg, "head")
    assert "notes" in {c["name"] for c in inspect(create_engine(url)).get_columns("orders")}
