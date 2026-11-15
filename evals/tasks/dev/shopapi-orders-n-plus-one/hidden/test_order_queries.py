from __future__ import annotations

from contextlib import contextmanager

import pytest
from sqlalchemy import event


@contextmanager
def count_queries(app):
    statements: list[str] = []

    def before(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(app.state.db.engine, "before_cursor_execute", before)
    try:
        yield statements
    finally:
        event.remove(app.state.db.engine, "before_cursor_execute", before)


@pytest.fixture
def many_orders(client, auth_headers, make_product):
    products = [make_product(stock=100) for _ in range(3)]
    for i in range(20):
        items = [{"product_id": p.id, "quantity": 1 + (i + j) % 3} for j, p in enumerate(products[: 1 + i % 3])]
        assert client.post("/orders", json={"items": items}, headers=auth_headers).status_code == 201


def test_my_orders_constant_queries(client, app, auth_headers, many_orders) -> None:
    with count_queries(app) as statements:
        page = client.get("/orders", params={"size": 20}, headers=auth_headers).json()
    assert len(page["items"]) == 20
    assert all(order["items"] for order in page["items"])
    assert len(statements) <= 6, statements


def test_admin_orders_constant_queries(client, app, admin_headers, many_orders) -> None:
    with count_queries(app) as statements:
        page = client.get("/admin/orders", params={"size": 20}, headers=admin_headers).json()
    assert len(page["items"]) == 20
    assert len(statements) <= 6, statements


def test_listing_content_is_unchanged(client, auth_headers, many_orders) -> None:
    listed = client.get("/orders", params={"size": 5}, headers=auth_headers).json()["items"]
    for order in listed:
        assert client.get(f"/orders/{order['id']}", headers=auth_headers).json() == order
