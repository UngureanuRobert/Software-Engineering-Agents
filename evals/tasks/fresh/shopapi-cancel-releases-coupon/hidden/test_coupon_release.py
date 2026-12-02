from __future__ import annotations

from fastapi.testclient import TestClient


def make_coupon(client: TestClient, headers, **fields) -> None:
    payload = {"code": "THANKYOU", "percent_off": 10, **fields}
    assert client.post("/coupons", json=payload, headers=headers).status_code == 201


def place(client: TestClient, headers, product_id: int, coupon: str | None = "THANKYOU"):
    payload = {"items": [{"product_id": product_id, "quantity": 1}], "coupon_code": coupon}
    return client.post("/orders", json=payload, headers=headers)


def redemptions(client: TestClient, admin_headers) -> int:
    return client.get("/coupons/THANKYOU", headers=admin_headers).json()["redemptions"]


def test_single_use_coupon_is_usable_again_after_cancel(client, admin_headers, auth_headers, make_product) -> None:
    make_coupon(client, admin_headers, max_redemptions=1)
    product = make_product(stock=10)
    first = place(client, auth_headers, product.id)
    assert first.status_code == 201
    assert place(client, auth_headers, product.id).status_code == 400
    assert client.post(f"/orders/{first.json()['id']}/cancel", headers=auth_headers).status_code == 200
    assert redemptions(client, admin_headers) == 0
    assert place(client, auth_headers, product.id).status_code == 201
    assert redemptions(client, admin_headers) == 1


def test_a_second_cancel_does_not_release_twice(client, admin_headers, auth_headers, make_product) -> None:
    make_coupon(client, admin_headers, max_redemptions=3)
    product = make_product(stock=10)
    first = place(client, auth_headers, product.id).json()
    place(client, auth_headers, product.id)
    assert redemptions(client, admin_headers) == 2
    assert client.post(f"/orders/{first['id']}/cancel", headers=auth_headers).status_code == 200
    again = client.post(f"/orders/{first['id']}/cancel", headers=auth_headers)
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "already_cancelled"
    assert redemptions(client, admin_headers) == 1


def test_orders_without_a_coupon_leave_coupons_alone(client, admin_headers, auth_headers, make_product) -> None:
    make_coupon(client, admin_headers)
    product = make_product(stock=10)
    place(client, auth_headers, product.id)
    plain = place(client, auth_headers, product.id, coupon=None).json()
    assert client.post(f"/orders/{plain['id']}/cancel", headers=auth_headers).status_code == 200
    assert redemptions(client, admin_headers) == 1


def test_an_administrator_cancelling_releases_too(client, admin_headers, auth_headers, make_product) -> None:
    make_coupon(client, admin_headers, max_redemptions=1)
    product = make_product(stock=10)
    placed = place(client, auth_headers, product.id).json()
    assert client.post(f"/orders/{placed['id']}/cancel", headers=admin_headers).status_code == 200
    assert redemptions(client, admin_headers) == 0
