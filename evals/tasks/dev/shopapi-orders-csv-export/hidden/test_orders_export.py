from __future__ import annotations

import csv
import io
from datetime import UTC, datetime

import pytest

HEADER = ["order_id", "created_at", "status", "items", "subtotal", "discount", "tax", "total", "currency"]


def rows(response) -> list[dict[str, str]]:
    reader = csv.reader(io.StringIO(response.text))
    header = next(reader)
    assert header == HEADER
    return [dict(zip(header, row, strict=True)) for row in reader]


@pytest.fixture
def shop(client, auth_headers, make_user, login, make_product, frozen_clock):
    product = make_product(price_cents=1_234, stock=100)
    other_product = make_product(price_cents=500, stock=100)
    mine = []
    for quantity in (1, 3):
        payload = {"items": [{"product_id": product.id, "quantity": quantity}, {"product_id": other_product.id, "quantity": 1}]}
        mine.append(client.post("/orders", json=payload, headers=auth_headers).json())
        frozen_clock.advance(3600)
    client.post(f"/orders/{mine[0]['id']}/cancel", headers=auth_headers)
    bob = make_user("bob@example.com")
    bob_headers = login(bob.email)
    theirs = client.post("/orders", json={"items": [{"product_id": product.id, "quantity": 2}]}, headers=bob_headers).json()
    return mine, theirs, bob


def test_customer_exports_own_orders(client, auth_headers, shop) -> None:
    mine, _theirs, _bob = shop
    response = client.get("/orders/export.csv", headers=auth_headers)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"] == 'attachment; filename="orders.csv"'
    exported = rows(response)
    assert [int(r["order_id"]) for r in exported] == [mine[1]["id"], mine[0]["id"]]
    newest = exported[0]
    assert newest["status"] == "placed"
    assert newest["items"] == "4"
    assert newest["subtotal"] == "42.02"
    assert newest["tax"] == f"{mine[1]['tax_cents'] / 100:.2f}"
    assert newest["total"] == f"{mine[1]['total_cents'] / 100:.2f}"
    assert newest["discount"] == "0.00"
    assert newest["currency"] == "EUR"
    assert exported[1]["status"] == "cancelled"
    created = datetime.fromisoformat(newest["created_at"])
    assert created.tzinfo is not None
    assert created.astimezone(UTC) == datetime(2026, 3, 2, 11, 0, tzinfo=UTC)


def test_admin_exports_everything_or_one_customer(client, admin_headers, shop) -> None:
    mine, theirs, bob = shop
    everything = rows(client.get("/orders/export.csv", headers=admin_headers))
    assert sorted(int(r["order_id"]) for r in everything) == sorted([mine[0]["id"], mine[1]["id"], theirs["id"]])
    only_bob = rows(client.get("/orders/export.csv", params={"user_id": bob.id}, headers=admin_headers))
    assert [int(r["order_id"]) for r in only_bob] == [theirs["id"]]


def test_customer_cannot_export_others(client, auth_headers, shop) -> None:
    _mine, _theirs, bob = shop
    response = client.get("/orders/export.csv", params={"user_id": bob.id}, headers=auth_headers)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"


def test_export_needs_login(client) -> None:
    assert client.get("/orders/export.csv").status_code == 401


def test_existing_order_routes_still_work(client, auth_headers, shop) -> None:
    mine, _theirs, _bob = shop
    assert client.get(f"/orders/{mine[1]['id']}", headers=auth_headers).status_code == 200
    assert client.get("/orders", headers=auth_headers).json()["total"] == 2
