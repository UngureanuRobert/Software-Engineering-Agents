from __future__ import annotations

from app.models import Product


def stock(app, product_id: int) -> int:
    with app.state.db.session() as session:
        return session.get(Product, product_id).stock


def place(client, headers, product_id: int, quantity: int) -> dict:
    payload = {"items": [{"product_id": product_id, "quantity": quantity}]}
    response = client.post("/orders", json=payload, headers=headers)
    assert response.status_code == 201
    return response.json()


def test_second_cancel_is_rejected(client, app, auth_headers, make_product, frozen_clock) -> None:
    product = make_product(stock=5)
    order = place(client, auth_headers, product.id, 3)
    first = client.post(f"/orders/{order['id']}/cancel", headers=auth_headers)
    assert first.status_code == 200
    cancelled_at = first.json()["cancelled_at"]
    frozen_clock.advance(300)
    second = client.post(f"/orders/{order['id']}/cancel", headers=auth_headers)
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "already_cancelled"
    assert stock(app, product.id) == 5
    assert client.get(f"/orders/{order['id']}", headers=auth_headers).json()["cancelled_at"] == cancelled_at


def test_shipped_order_cannot_be_cancelled(client, app, auth_headers, admin_headers, make_product) -> None:
    product = make_product(stock=5)
    order = place(client, auth_headers, product.id, 2)
    for status in ("paid", "shipped"):
        client.post(f"/admin/orders/{order['id']}/status", json={"status": status}, headers=admin_headers)
    response = client.post(f"/orders/{order['id']}/cancel", headers=auth_headers)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "not_cancellable"
    assert stock(app, product.id) == 3


def test_paid_order_can_be_cancelled(client, app, auth_headers, admin_headers, make_product) -> None:
    product = make_product(stock=5)
    order = place(client, auth_headers, product.id, 2)
    client.post(f"/admin/orders/{order['id']}/status", json={"status": "paid"}, headers=admin_headers)
    assert client.post(f"/orders/{order['id']}/cancel", headers=auth_headers).status_code == 200
    assert stock(app, product.id) == 5
