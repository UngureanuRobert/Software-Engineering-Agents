from __future__ import annotations

import pytest


@pytest.fixture
def products(make_product):
    return [make_product(category="books" if i % 2 == 0 else "home") for i in range(7)]


def walk(client, **params) -> list[int]:
    seen: list[int] = []
    body = client.get("/products", params=params).json()
    seen += [p["id"] for p in body["items"]]
    for _ in range(50):
        if body["next_cursor"] is None:
            return seen
        body = client.get("/products", params={**params, "cursor": body["next_cursor"]}).json()
        seen += [p["id"] for p in body["items"]]
    raise AssertionError("cursor pagination did not terminate")


def test_first_page_has_cursor(client, products) -> None:
    body = client.get("/products", params={"size": 3}).json()
    assert [p["id"] for p in body["items"]] == [p.id for p in products[:3]]
    assert isinstance(body["next_cursor"], str) and body["next_cursor"]
    assert body["total"] == 7


def test_walk_visits_everything_once(client, products) -> None:
    assert walk(client, size=3) == [p.id for p in products]


def test_exact_multiple_has_no_trailing_cursor(client, make_product) -> None:
    for _ in range(4):
        make_product()
    first = client.get("/products", params={"size": 2}).json()
    second = client.get("/products", params={"size": 2, "cursor": first["next_cursor"]}).json()
    assert len(second["items"]) == 2
    assert second["next_cursor"] is None


def test_cursor_is_stable_under_changes(client, admin_headers, products, make_product) -> None:
    first = client.get("/products", params={"size": 3}).json()
    client.delete(f"/products/{products[0].id}", headers=admin_headers)
    added = make_product()
    rest = client.get("/products", params={"size": 10, "cursor": first["next_cursor"]}).json()
    assert [p["id"] for p in rest["items"]] == [p.id for p in products[3:]] + [added.id]


def test_filters_apply_with_cursor(client, products) -> None:
    assert walk(client, size=1, category="books") == [p.id for p in products if p.category == "books"]


def test_no_cursor_for_other_sorts_or_last_page(client, products) -> None:
    assert client.get("/products", params={"size": 3, "sort": "price"}).json()["next_cursor"] is None
    assert client.get("/products", params={"size": 50}).json()["next_cursor"] is None


@pytest.mark.parametrize("extra", [{"sort": "price"}, {"page": 2}])
def test_cursor_with_sort_or_page_is_rejected(client, products, extra) -> None:
    cursor = client.get("/products", params={"size": 2}).json()["next_cursor"]
    response = client.get("/products", params={"size": 2, "cursor": cursor, **extra})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_cursor"


@pytest.mark.parametrize("cursor", ["not-a-cursor", "%%%", "eyJhZnRlciI6ICJ4In0", ""])
def test_bad_cursor_is_rejected(client, products, cursor) -> None:
    response = client.get("/products", params={"cursor": cursor})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_cursor"


def test_page_based_requests_unchanged(client, products) -> None:
    body = client.get("/products", params={"size": 3, "page": 3}).json()
    assert [p["id"] for p in body["items"]] == [products[6].id]
    assert (body["page"], body["pages"], body["size"]) == (3, 3, 3)
