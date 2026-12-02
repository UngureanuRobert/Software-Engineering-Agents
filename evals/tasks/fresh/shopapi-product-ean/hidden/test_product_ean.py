from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

ROOT = Path(__file__).resolve().parents[2]
EAN = "5901234123457"
OTHER = "4006381333931"


def create(client, headers, sku: str, **fields):
    payload = {"sku": sku, "name": f"Product {sku}", "category": "tools", "price_cents": 500, **fields}
    return client.post("/products", json=payload, headers=headers)


def test_ean_on_create_and_in_the_representation(client, admin_headers) -> None:
    created = create(client, admin_headers, "A-1", ean=EAN)
    assert created.status_code == 201
    assert created.json()["ean"] == EAN
    assert client.get(f"/products/{created.json()['id']}").json()["ean"] == EAN
    plain = create(client, admin_headers, "A-2").json()
    assert plain["ean"] is None


@pytest.mark.parametrize("ean", ["590123412345", "59012341234570", "590123412345X", ""])
def test_an_ean_is_thirteen_digits(client, admin_headers, ean: str) -> None:
    assert create(client, admin_headers, "B-1", ean=ean).status_code == 422


def test_another_products_ean_is_rejected_on_create(client, admin_headers) -> None:
    create(client, admin_headers, "C-1", ean=EAN)
    response = create(client, admin_headers, "C-2", ean=EAN)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ean_taken"


def test_update(client, admin_headers) -> None:
    first = create(client, admin_headers, "D-1", ean=EAN).json()
    second = create(client, admin_headers, "D-2").json()
    taken = client.patch(f"/products/{second['id']}", json={"ean": EAN}, headers=admin_headers)
    assert taken.status_code == 409
    assert taken.json()["error"]["code"] == "ean_taken"
    own = client.patch(f"/products/{first['id']}", json={"ean": EAN, "name": "Renamed"}, headers=admin_headers)
    assert own.status_code == 200
    assert own.json()["ean"] == EAN
    moved = client.patch(f"/products/{second['id']}", json={"ean": OTHER}, headers=admin_headers)
    assert moved.status_code == 200
    assert moved.json()["ean"] == OTHER
    bad = client.patch(f"/products/{second['id']}", json={"ean": "123"}, headers=admin_headers)
    assert bad.status_code == 422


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
    assert "ean" in columns and columns["ean"]["nullable"] is True
    command.downgrade(cfg, "0002")
    columns = {c["name"] for c in inspect(create_engine(url)).get_columns("products")}
    assert "ean" not in columns
