from __future__ import annotations

import pytest

from app.models import Product


@pytest.fixture
def victim_order(client, auth_headers, make_product):
    product = make_product(stock=5)
    payload = {"items": [{"product_id": product.id, "quantity": 2}]}
    order = client.post("/orders", json=payload, headers=auth_headers).json()
    return order, product


@pytest.fixture
def mallory(make_user, login):
    return login(make_user("mallory@example.com").email)


def test_other_customer_cannot_read(client, victim_order, mallory) -> None:
    order, _ = victim_order
    response = client.get(f"/orders/{order['id']}", headers=mallory)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_other_customer_cannot_cancel(client, app, victim_order, mallory, auth_headers) -> None:
    order, product = victim_order
    response = client.post(f"/orders/{order['id']}/cancel", headers=mallory)
    assert response.status_code == 404
    assert client.get(f"/orders/{order['id']}", headers=auth_headers).json()["status"] == "placed"
    with app.state.db.session() as session:
        assert session.get(Product, product.id).stock == 3


def test_other_customer_cannot_get_invoice(client, victim_order, mallory) -> None:
    order, _ = victim_order
    assert client.get(f"/orders/{order['id']}/invoice", headers=mallory).status_code == 404


def test_missing_and_foreign_orders_look_the_same(client, victim_order, mallory) -> None:
    order, _ = victim_order
    foreign = client.get(f"/orders/{order['id']}", headers=mallory)
    missing = client.get("/orders/987654", headers=mallory)
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()


def test_owner_and_admin_keep_access(client, victim_order, auth_headers, admin_headers) -> None:
    order, _ = victim_order
    assert client.get(f"/orders/{order['id']}", headers=auth_headers).status_code == 200
    assert client.get(f"/orders/{order['id']}", headers=admin_headers).status_code == 200
    assert client.get(f"/orders/{order['id']}/invoice", headers=admin_headers).status_code == 200
