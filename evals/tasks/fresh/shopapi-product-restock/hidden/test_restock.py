from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models import AuditLog, Product


def stock_of(app, product_id: int) -> int:
    with app.state.db.session() as session:
        return session.get(Product, product_id).stock


def test_restock_adds_to_the_stock(client, app, admin_headers, make_product) -> None:
    product = make_product(stock=3)
    response = client.post(f"/products/{product.id}/restock", json={"quantity": 25}, headers=admin_headers)
    assert response.status_code == 200
    assert response.json()["stock"] == 28
    client.post(f"/products/{product.id}/restock", json={"quantity": 2}, headers=admin_headers)
    assert stock_of(app, product.id) == 30


@pytest.mark.parametrize("quantity", [0, -4, 10_001])
def test_quantity_bounds(client, app, admin_headers, make_product, quantity) -> None:
    product = make_product(stock=3)
    response = client.post(f"/products/{product.id}/restock", json={"quantity": quantity}, headers=admin_headers)
    assert response.status_code == 422
    assert stock_of(app, product.id) == 3


def test_the_largest_quantity_is_accepted(client, admin_headers, make_product) -> None:
    product = make_product(stock=0)
    response = client.post(f"/products/{product.id}/restock", json={"quantity": 10_000}, headers=admin_headers)
    assert response.status_code == 200
    assert response.json()["stock"] == 10_000


def test_unknown_product(client, admin_headers) -> None:
    assert client.post("/products/9999/restock", json={"quantity": 1}, headers=admin_headers).status_code == 404


def test_customers_cannot_restock(client, app, auth_headers, make_product) -> None:
    product = make_product(stock=3)
    response = client.post(f"/products/{product.id}/restock", json={"quantity": 5}, headers=auth_headers)
    assert response.status_code == 403
    assert stock_of(app, product.id) == 3


def test_archived_products_can_be_restocked(client, app, admin_headers, make_product) -> None:
    product = make_product(stock=1, is_active=False)
    response = client.post(f"/products/{product.id}/restock", json={"quantity": 5}, headers=admin_headers)
    assert response.status_code == 200
    assert stock_of(app, product.id) == 6


def test_restock_is_audited(client, app, admin, admin_headers, make_product) -> None:
    product = make_product(stock=1)
    client.post(f"/products/{product.id}/restock", json={"quantity": 7}, headers=admin_headers)
    with app.state.db.session() as session:
        logs = list(session.scalars(select(AuditLog).where(AuditLog.action == "product.restocked")))
    assert len(logs) == 1
    assert logs[0].entity == "product" and logs[0].entity_id == str(product.id)
    assert logs[0].actor_id == admin.id
    assert "7" in logs[0].details
