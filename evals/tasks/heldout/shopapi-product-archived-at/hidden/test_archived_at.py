from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

ROOT = Path(__file__).resolve().parents[2]
FROZEN = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)


def parse(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value).astimezone(UTC)


def test_active_products_have_no_archive_date(client, make_product) -> None:
    product = make_product()
    assert client.get(f"/products/{product.id}").json()["archived_at"] is None


def test_archive_and_restore(client, admin_headers, make_product, frozen_clock) -> None:
    product = make_product()
    frozen_clock.advance(60)
    assert client.delete(f"/products/{product.id}", headers=admin_headers).status_code == 204
    archived = client.patch(f"/products/{product.id}", json={}, headers=admin_headers).json()
    assert archived["is_active"] is False
    assert parse(archived["archived_at"]) == datetime(2026, 3, 2, 10, 1, tzinfo=UTC)
    restored = client.patch(f"/products/{product.id}", json={"is_active": True}, headers=admin_headers).json()
    assert restored["is_active"] is True
    assert restored["archived_at"] is None


def test_deactivate_via_patch_sets_date_once(client, admin_headers, make_product, frozen_clock) -> None:
    product = make_product()
    first = client.patch(f"/products/{product.id}", json={"is_active": False}, headers=admin_headers).json()
    assert parse(first["archived_at"]) == FROZEN
    frozen_clock.advance(3600)
    second = client.patch(f"/products/{product.id}", json={"is_active": False}, headers=admin_headers).json()
    assert parse(second["archived_at"]) == FROZEN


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
    columns = {c["name"]: c for c in inspect(create_engine(url)).get_columns("products")}
    assert columns["archived_at"]["nullable"] is True
    command.downgrade(cfg, "0002")
    assert "archived_at" not in {c["name"] for c in inspect(create_engine(url)).get_columns("products")}
