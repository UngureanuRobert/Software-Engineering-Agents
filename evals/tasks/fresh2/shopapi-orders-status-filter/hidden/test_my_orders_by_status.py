from __future__ import annotations


def place(client, headers, product_id: int) -> dict:
    payload = {"items": [{"product_id": product_id, "quantity": 1}]}
    response = client.post("/orders", json=payload, headers=headers)
    assert response.status_code == 201
    return response.json()


def ids(response) -> list[int]:
    assert response.status_code == 200
    return [order["id"] for order in response.json()["items"]]


def test_only_my_orders_with_that_status(client, auth_headers, admin_headers, make_user, login, make_product) -> None:
    product = make_product(stock=50)
    placed = place(client, auth_headers, product.id)
    paid = place(client, auth_headers, product.id)
    cancelled = place(client, auth_headers, product.id)
    client.post(f"/admin/orders/{paid['id']}/status", json={"status": "paid"}, headers=admin_headers)
    client.post(f"/orders/{cancelled['id']}/cancel", headers=auth_headers)
    other = login(make_user("other@example.com").email)
    place(client, other, product.id)

    assert ids(client.get("/orders", params={"status": "placed"}, headers=auth_headers)) == [placed["id"]]
    assert ids(client.get("/orders", params={"status": "paid"}, headers=auth_headers)) == [paid["id"]]
    assert ids(client.get("/orders", params={"status": "cancelled"}, headers=auth_headers)) == [cancelled["id"]]
    assert ids(client.get("/orders", params={"status": "shipped"}, headers=auth_headers)) == []
    assert ids(client.get("/orders", headers=auth_headers)) == [cancelled["id"], paid["id"], placed["id"]]


def test_the_page_counts_follow_the_filter(client, auth_headers, make_product) -> None:
    product = make_product(stock=50)
    orders = [place(client, auth_headers, product.id) for _ in range(5)]
    for order in orders[:3]:
        client.post(f"/orders/{order['id']}/cancel", headers=auth_headers)
    body = client.get("/orders", params={"status": "cancelled", "size": 2}, headers=auth_headers).json()
    assert body["total"] == 3 and body["pages"] == 2 and len(body["items"]) == 2
    body = client.get("/orders", params={"status": "placed", "size": 2}, headers=auth_headers).json()
    assert body["total"] == 2 and body["pages"] == 1


def test_an_unknown_status_is_rejected(client, auth_headers) -> None:
    response = client.get("/orders", params={"status": "lost"}, headers=auth_headers)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"
