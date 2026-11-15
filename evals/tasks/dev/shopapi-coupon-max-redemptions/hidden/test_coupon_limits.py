from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.models import Order


def make_coupon(client: TestClient, headers, **fields) -> None:
    payload = {"code": "LIMITED", "percent_off": 10, **fields}
    assert client.post("/coupons", json=payload, headers=headers).status_code == 201


def order(client: TestClient, headers, product_id: int):
    payload = {"items": [{"product_id": product_id, "quantity": 1}], "coupon_code": "LIMITED"}
    return client.post("/orders", json=payload, headers=headers)


def test_limit_is_exact(client, admin_headers, auth_headers, make_product) -> None:
    make_coupon(client, admin_headers, max_redemptions=2)
    product = make_product(stock=10)
    assert order(client, auth_headers, product.id).status_code == 201
    assert order(client, auth_headers, product.id).status_code == 201
    third = order(client, auth_headers, product.id)
    assert third.status_code == 400
    assert third.json()["error"] == {"code": "coupon_rejected", "message": "coupon fully redeemed"}
    assert client.get("/coupons/LIMITED", headers=admin_headers).json()["redemptions"] == 2


def test_single_use_coupon(client, admin_headers, auth_headers, make_product, app) -> None:
    make_coupon(client, admin_headers, max_redemptions=1)
    product = make_product(stock=10)
    assert order(client, auth_headers, product.id).status_code == 201
    assert order(client, auth_headers, product.id).status_code == 400
    with app.state.db.session() as session:
        assert session.scalar(select(func.count()).select_from(Order)) == 1


def test_unlimited_coupon(client, admin_headers, auth_headers, make_product) -> None:
    make_coupon(client, admin_headers)
    product = make_product(stock=10)
    for _ in range(5):
        assert order(client, auth_headers, product.id).status_code == 201
    assert client.get("/coupons/LIMITED", headers=admin_headers).json()["redemptions"] == 5
