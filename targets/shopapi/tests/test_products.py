from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def catalog(make_product):
    return [
        make_product(
            name="Python Tricks", category="books", price_cents=2_500, description="a book about python"
        ),
        make_product(name="Clean Code", category="books", price_cents=3_200),
        make_product(name="USB Cable", category="electronics", price_cents=900),
        make_product(name="Desk Lamp", category="home", price_cents=4_500, description="warm light"),
        make_product(name="Old Gadget", category="electronics", price_cents=100, is_active=False),
    ]


def test_list_products_hides_inactive(client: TestClient, catalog) -> None:
    body = client.get("/products").json()
    assert body["total"] == 4
    assert [p["name"] for p in body["items"]] == ["Python Tricks", "Clean Code", "USB Cable", "Desk Lamp"]
    assert body["page"] == 1
    assert body["pages"] == 1


def test_pagination(client: TestClient, catalog) -> None:
    body = client.get("/products", params={"size": 3, "page": 2}).json()
    assert [p["name"] for p in body["items"]] == ["Desk Lamp"]
    assert body["pages"] == 2
    assert body["size"] == 3


@pytest.mark.parametrize("params", [{"page": 0}, {"size": 0}, {"size": 101}])
def test_bad_pagination(client: TestClient, params) -> None:
    assert client.get("/products", params=params).status_code == 422


def test_filter_by_category(client: TestClient, catalog) -> None:
    body = client.get("/products", params={"category": "books"}).json()
    assert {p["name"] for p in body["items"]} == {"Python Tricks", "Clean Code"}


def test_search_name_and_description(client: TestClient, catalog) -> None:
    assert [p["name"] for p in client.get("/products", params={"q": "PYTHON"}).json()["items"]] == [
        "Python Tricks"
    ]
    assert [p["name"] for p in client.get("/products", params={"q": "light"}).json()["items"]] == [
        "Desk Lamp"
    ]


def test_price_range(client: TestClient, catalog) -> None:
    body = client.get("/products", params={"min_price_cents": 1_000, "max_price_cents": 3_200}).json()
    assert {p["name"] for p in body["items"]} == {"Python Tricks", "Clean Code"}


@pytest.mark.parametrize(
    ("sort", "expected"),
    [
        ("price", ["USB Cable", "Python Tricks", "Clean Code", "Desk Lamp"]),
        ("-price", ["Desk Lamp", "Clean Code", "Python Tricks", "USB Cable"]),
        ("name", ["Clean Code", "Desk Lamp", "Python Tricks", "USB Cable"]),
    ],
)
def test_sorting(client: TestClient, catalog, sort, expected) -> None:
    assert [p["name"] for p in client.get("/products", params={"sort": sort}).json()["items"]] == expected


def test_unknown_sort_rejected(client: TestClient, catalog) -> None:
    response = client.get("/products", params={"sort": "price; DROP TABLE products"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_sort"


def test_get_product(client: TestClient, catalog) -> None:
    response = client.get(f"/products/{catalog[0].id}")
    assert response.status_code == 200
    assert response.json()["sku"] == catalog[0].sku


def test_get_inactive_product_is_404(client: TestClient, catalog) -> None:
    assert client.get(f"/products/{catalog[4].id}").status_code == 404


def test_admin_creates_product(client: TestClient, admin_headers) -> None:
    payload = {"sku": "NEW-1", "name": "New", "category": "books", "price_cents": 1_234, "stock": 3}
    response = client.post("/products", json=payload, headers=admin_headers)
    assert response.status_code == 201
    assert response.json()["price_cents"] == 1_234
    assert (
        client.post("/products", json=payload, headers=admin_headers).json()["error"]["code"] == "sku_taken"
    )


def test_customer_cannot_create_product(client: TestClient, auth_headers) -> None:
    payload = {"sku": "NEW-1", "name": "New", "category": "books", "price_cents": 1_234}
    assert client.post("/products", json=payload, headers=auth_headers).status_code == 403


def test_admin_updates_product(client: TestClient, admin_headers, catalog) -> None:
    response = client.patch(f"/products/{catalog[1].id}", json={"price_cents": 2_999}, headers=admin_headers)
    assert response.status_code == 200
    assert response.json()["price_cents"] == 2_999
    assert response.json()["name"] == "Clean Code"


def test_archive_product(client: TestClient, admin_headers, catalog) -> None:
    assert client.delete(f"/products/{catalog[2].id}", headers=admin_headers).status_code == 204
    assert client.get(f"/products/{catalog[2].id}").status_code == 404
    assert client.get("/products").json()["total"] == 3


def test_reviews(client: TestClient, auth_headers, catalog) -> None:
    product_id = catalog[0].id
    response = client.post(
        f"/products/{product_id}/reviews", json={"rating": 5, "body": "great"}, headers=auth_headers
    )
    assert response.status_code == 201
    again = client.post(f"/products/{product_id}/reviews", json={"rating": 4}, headers=auth_headers)
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "already_reviewed"
    reviews = client.get(f"/products/{product_id}/reviews").json()
    assert [r["rating"] for r in reviews] == [5]


@pytest.mark.parametrize("rating", [0, 6])
def test_review_rating_bounds(client: TestClient, auth_headers, catalog, rating) -> None:
    response = client.post(
        f"/products/{catalog[0].id}/reviews", json={"rating": rating}, headers=auth_headers
    )
    assert response.status_code == 422
