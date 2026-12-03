from __future__ import annotations


def place(client, headers, product_id: int, quantity: int = 1) -> dict:
    payload = {"items": [{"product_id": product_id, "quantity": quantity}]}
    response = client.post("/orders", json=payload, headers=headers)
    assert response.status_code == 201
    return response.json()


def report(client, headers) -> dict:
    params = {"start": "2026-03-01", "end": "2026-03-10"}
    response = client.get("/admin/reports/sales", params=params, headers=headers)
    assert response.status_code == 200
    return response.json()


def test_cancelled_orders_are_left_out(client, auth_headers, admin_headers, make_product, frozen_clock) -> None:
    product = make_product(price_cents=2_000, stock=50)
    kept = place(client, auth_headers, product.id)
    gone = place(client, auth_headers, product.id, 3)
    client.post(f"/orders/{gone['id']}/cancel", headers=auth_headers)
    body = report(client, admin_headers)
    assert body["orders"] == 1
    assert body["revenue_cents"] == kept["total_cents"]
    assert body["days"] == [{"day": "2026-03-02", "orders": 1, "revenue_cents": kept["total_cents"]}]


def test_an_order_cancelled_a_day_later_is_left_out(
    client, auth_headers, admin_headers, make_product, frozen_clock
) -> None:
    product = make_product(price_cents=2_000, stock=50)
    gone = place(client, auth_headers, product.id)
    frozen_clock.advance(86_400)
    kept = place(client, auth_headers, product.id, 2)
    client.post(f"/orders/{gone['id']}/cancel", headers=auth_headers)
    body = report(client, admin_headers)
    assert body["orders"] == 1
    assert body["revenue_cents"] == kept["total_cents"]
    assert [d["day"] for d in body["days"]] == ["2026-03-03"]


def test_a_day_of_only_cancelled_orders_does_not_appear(
    client, auth_headers, admin_headers, make_product, frozen_clock
) -> None:
    product = make_product(price_cents=2_000, stock=50)
    for _ in range(2):
        gone = place(client, auth_headers, product.id)
        client.post(f"/orders/{gone['id']}/cancel", headers=auth_headers)
    body = report(client, admin_headers)
    assert body == {"currency": "EUR", "orders": 0, "revenue_cents": 0, "days": []}
