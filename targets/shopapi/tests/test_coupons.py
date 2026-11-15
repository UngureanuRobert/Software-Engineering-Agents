from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient


def create(client: TestClient, headers, **fields):
    payload = {"code": "SAVE10", "percent_off": 10}
    payload.update(fields)
    return client.post("/coupons", json=payload, headers=headers)


def order(client: TestClient, headers, product_id: int, quantity: int = 1, coupon: str | None = None):
    payload = {"items": [{"product_id": product_id, "quantity": quantity}], "coupon_code": coupon}
    return client.post("/orders", json=payload, headers=headers)


def test_admin_creates_coupon(client: TestClient, admin_headers) -> None:
    response = create(client, admin_headers, code="save10")
    assert response.status_code == 201
    assert response.json()["code"] == "SAVE10"
    assert create(client, admin_headers).json()["error"]["code"] == "coupon_exists"


def test_coupon_needs_a_discount(client: TestClient, admin_headers) -> None:
    response = create(client, admin_headers, percent_off=0)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "coupon_rejected"


def test_customer_cannot_create_coupon(client: TestClient, auth_headers) -> None:
    assert create(client, auth_headers).status_code == 403


def test_coupon_applies_to_order(client: TestClient, admin_headers, auth_headers, make_product) -> None:
    create(client, admin_headers)
    product = make_product(price_cents=5_000)
    body = order(client, auth_headers, product.id, 2, coupon="save10").json()
    assert body["coupon_code"] == "SAVE10"
    assert body["discount_cents"] == 1_000
    assert body["tax_cents"] == 1_710
    assert body["total_cents"] == 10_710
    assert client.get("/coupons/SAVE10", headers=admin_headers).json()["redemptions"] == 1


def test_unknown_coupon(client: TestClient, auth_headers, make_product) -> None:
    response = order(client, auth_headers, make_product().id, coupon="NOPE")
    assert response.status_code == 400
    assert response.json()["error"]["message"] == "unknown coupon"


def test_expired_coupon(client: TestClient, admin_headers, auth_headers, make_product, frozen_clock) -> None:
    expires = (frozen_clock.now() + timedelta(hours=1)).isoformat()
    create(client, admin_headers, expires_at=expires)
    product = make_product(stock=10)
    assert order(client, auth_headers, product.id, coupon="SAVE10").status_code == 201
    frozen_clock.advance(3600)
    response = order(client, auth_headers, product.id, coupon="SAVE10")
    assert response.status_code == 400
    assert response.json()["error"]["message"] == "coupon expired"


def test_coupon_minimum_subtotal(client: TestClient, admin_headers, auth_headers, make_product) -> None:
    create(client, admin_headers, min_subtotal_cents=3_000)
    product = make_product(price_cents=1_000)
    assert order(client, auth_headers, product.id, 2, coupon="SAVE10").status_code == 400
    assert order(client, auth_headers, product.id, 3, coupon="SAVE10").status_code == 201


def test_rejected_coupon_does_not_touch_stock(client: TestClient, app, auth_headers, make_product) -> None:
    from app.models import Product

    product = make_product(stock=4)
    order(client, auth_headers, product.id, 2, coupon="MISSING")
    with app.state.db.session() as session:
        assert session.get(Product, product.id).stock == 4  # type: ignore[union-attr]
