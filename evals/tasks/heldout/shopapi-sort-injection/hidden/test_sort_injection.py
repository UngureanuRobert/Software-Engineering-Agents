from __future__ import annotations

import pytest
from sqlalchemy import event


@pytest.fixture
def products(make_product):
    return [make_product(name=n, price_cents=p) for n, p in (("Banana", 300), ("Apple", 500), ("Cherry", 100))]


@pytest.mark.parametrize(
    "sort",
    [
        "(CASE WHEN (SELECT substr(email,1,1) FROM users LIMIT 1)='a' THEN name ELSE price_cents END)",
        "name DESC",
        "price_cents",
        "1",
        "name; DROP TABLE products",
        "-name",
        "",
        "id--",
    ],
)
def test_unknown_sorts_are_rejected_before_sql(client, app, products, sort) -> None:
    statements: list[str] = []

    def before(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(app.state.db.engine, "before_cursor_execute", before)
    try:
        response = client.get("/products", params={"sort": sort})
    finally:
        event.remove(app.state.db.engine, "before_cursor_execute", before)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_sort"
    assert not any("CASE WHEN" in s or "DROP" in s for s in statements)


@pytest.mark.parametrize(
    ("sort", "expected"),
    [
        ("id", ["Banana", "Apple", "Cherry"]),
        ("price", ["Cherry", "Banana", "Apple"]),
        ("-price", ["Apple", "Banana", "Cherry"]),
        ("name", ["Apple", "Banana", "Cherry"]),
    ],
)
def test_documented_sorts_work(client, products, sort, expected) -> None:
    assert [p["name"] for p in client.get("/products", params={"sort": sort}).json()["items"]] == expected
