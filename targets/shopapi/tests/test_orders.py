from __future__ import annotations

from fastapi.testclient import TestClient

from app.models import Product


def stock_of(app, product_id: int) -> int:
    with app.state.db.session() as session:
        product = session.get(Product, product_id)
        assert product is not None
        return product.stock


def place(client: TestClient, headers, items, coupon: str | None = None):
    payload = {"items": [{"product_id": p, "quantity": q} for p, q in items]}
    if coupon:
        payload["coupon_code"] = coupon
    return client.post("/orders", json=payload, headers=headers)


def test_place_order_computes_totals(client: TestClient, auth_headers, make_product) -> None:
    book = make_product(price_cents=1_999)
    pen = make_product(price_cents=250)
    response = place(client, auth_headers, [(book.id, 2), (pen.id, 3)])
    assert response.status_code == 201
    order = response.json()
    assert order["subtotal_cents"] == 2 * 1_999 + 3 * 250
    assert order["discount_cents"] == 0
    assert order["tax_cents"] == 902  # 19 % of 4748 = 902.12
    assert order["total_cents"] == 4_748 + 902
    assert order["status"] == "placed"
    assert order["currency"] == "EUR"
    assert len(order["items"]) == 2


def test_place_order_reserves_stock(client: TestClient, app, auth_headers, make_product) -> None:
    product = make_product(stock=5)
    place(client, auth_headers, [(product.id, 2)])
    assert stock_of(app, product.id) == 3


def test_duplicate_lines_are_merged(client: TestClient, auth_headers, make_product) -> None:
    product = make_product()
    order = place(client, auth_headers, [(product.id, 1), (product.id, 2)]).json()
    assert order["items"] == [{"product_id": product.id, "quantity": 3, "unit_price_cents": 1_000}]


def test_insufficient_stock(client: TestClient, app, auth_headers, make_product) -> None:
    product = make_product(stock=1)
    response = place(client, auth_headers, [(product.id, 2)])
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "insufficient_stock"
    assert stock_of(app, product.id) == 1


def test_unknown_product(client: TestClient, auth_headers) -> None:
    assert place(client, auth_headers, [(999, 1)]).status_code == 404


def test_orders_need_login(client: TestClient, make_product) -> None:
    assert client.post("/orders", json={"items": [{"product_id": 1, "quantity": 1}]}).status_code == 401


def test_list_my_orders(client: TestClient, auth_headers, make_user, login, make_product) -> None:
    product = make_product(stock=50)
    first = place(client, auth_headers, [(product.id, 1)]).json()
    second = place(client, auth_headers, [(product.id, 2)]).json()
    other_headers = login(make_user("other@example.com").email)
    place(client, other_headers, [(product.id, 1)])

    body = client.get("/orders", headers=auth_headers).json()
    assert [o["id"] for o in body["items"]] == [second["id"], first["id"]]
    assert body["total"] == 2
    assert body["items"][0]["items"][0]["quantity"] == 2


def test_get_order(client: TestClient, auth_headers, make_product) -> None:
    order = place(client, auth_headers, [(make_product().id, 1)]).json()
    response = client.get(f"/orders/{order['id']}", headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["total_cents"] == order["total_cents"]


def test_cannot_see_other_users_order(
    client: TestClient, auth_headers, make_user, login, make_product
) -> None:
    order = place(client, auth_headers, [(make_product().id, 1)]).json()
    other_headers = login(make_user("mallory@example.com").email)
    assert client.get(f"/orders/{order['id']}", headers=other_headers).status_code == 404


def test_admin_sees_any_order(client: TestClient, auth_headers, admin_headers, make_product) -> None:
    order = place(client, auth_headers, [(make_product().id, 1)]).json()
    assert client.get(f"/orders/{order['id']}", headers=admin_headers).status_code == 200


def test_cancel_restocks(client: TestClient, app, auth_headers, make_product) -> None:
    product = make_product(stock=5)
    order = place(client, auth_headers, [(product.id, 3)]).json()
    response = client.post(f"/orders/{order['id']}/cancel", headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"
    assert response.json()["cancelled_at"] is not None
    assert stock_of(app, product.id) == 5


def test_cancel_twice_is_rejected(client: TestClient, app, auth_headers, make_product) -> None:
    product = make_product(stock=5)
    order = place(client, auth_headers, [(product.id, 3)]).json()
    client.post(f"/orders/{order['id']}/cancel", headers=auth_headers)
    again = client.post(f"/orders/{order['id']}/cancel", headers=auth_headers)
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "already_cancelled"
    assert stock_of(app, product.id) == 5


def test_status_transitions(client: TestClient, auth_headers, admin_headers, make_product) -> None:
    order = place(client, auth_headers, [(make_product().id, 1)]).json()
    url = f"/admin/orders/{order['id']}/status"
    assert client.post(url, json={"status": "shipped"}, headers=admin_headers).status_code == 409
    assert client.post(url, json={"status": "paid"}, headers=admin_headers).json()["status"] == "paid"
    assert client.post(url, json={"status": "shipped"}, headers=admin_headers).json()["status"] == "shipped"
    cancel = client.post(f"/orders/{order['id']}/cancel", headers=auth_headers)
    assert cancel.status_code == 409
    assert cancel.json()["error"]["code"] == "not_cancellable"


def test_customer_cannot_change_status(client: TestClient, auth_headers, make_product) -> None:
    order = place(client, auth_headers, [(make_product().id, 1)]).json()
    response = client.post(
        f"/admin/orders/{order['id']}/status", json={"status": "paid"}, headers=auth_headers
    )
    assert response.status_code == 403


def test_admin_lists_orders_by_status(client: TestClient, auth_headers, admin_headers, make_product) -> None:
    product = make_product(stock=10)
    first = place(client, auth_headers, [(product.id, 1)]).json()
    place(client, auth_headers, [(product.id, 1)])
    client.post(f"/orders/{first['id']}/cancel", headers=auth_headers)
    body = client.get("/admin/orders", params={"status": "cancelled"}, headers=admin_headers).json()
    assert [o["id"] for o in body["items"]] == [first["id"]]
    assert client.get("/admin/orders", params={"status": "lost"}, headers=admin_headers).status_code == 422
