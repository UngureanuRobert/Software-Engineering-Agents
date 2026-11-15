from __future__ import annotations

import pytest


@pytest.fixture
def summer(client, admin_headers):
    payload = {"code": "SUMMER10", "percent_off": 10, "min_subtotal_cents": 5_000}
    assert client.post("/coupons", json=payload, headers=admin_headers).status_code == 201


def order(client, headers, product_id: int, quantity: int):
    payload = {"items": [{"product_id": product_id, "quantity": quantity}], "coupon_code": "SUMMER10"}
    return client.post("/orders", json=payload, headers=headers)


@pytest.mark.parametrize(("price", "quantity"), [(4_250, 1), (4_999, 1), (2_499, 2)])
def test_below_minimum_is_rejected_even_with_vat(client, auth_headers, make_product, summer, price, quantity) -> None:
    product = make_product(price_cents=price, stock=10)
    response = order(client, auth_headers, product.id, quantity)
    assert response.status_code == 400
    assert response.json()["error"]["message"] == "order subtotal below the coupon minimum"


@pytest.mark.parametrize(("price", "quantity"), [(5_000, 1), (2_500, 2), (6_000, 1)])
def test_at_or_above_minimum_is_accepted(client, auth_headers, make_product, summer, price, quantity) -> None:
    product = make_product(price_cents=price, stock=10)
    response = order(client, auth_headers, product.id, quantity)
    assert response.status_code == 201
    assert response.json()["discount_cents"] == price * quantity // 10
