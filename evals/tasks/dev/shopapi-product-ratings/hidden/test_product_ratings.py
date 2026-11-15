from __future__ import annotations

from contextlib import contextmanager

import pytest
from sqlalchemy import event

from app import clock
from app.models import Review


@pytest.fixture
def add_reviews(app, make_user):
    def _add(product, ratings: list[int]) -> None:
        with app.state.db.session() as session:
            for rating in ratings:
                user = make_user()
                session.add(Review(product_id=product.id, user_id=user.id, rating=rating, body="", created_at=clock.now()))

    return _add


@pytest.mark.parametrize(
    ("ratings", "average"),
    [([5, 4], 4.5), ([4, 4, 5, 4], 4.3), ([3, 4, 4], 3.7), ([1, 2], 1.5), ([5], 5.0), ([2, 2, 3, 3, 3, 3, 3, 3], 2.8)],
)
def test_average_rating(client, make_product, add_reviews, ratings, average) -> None:
    product = make_product()
    add_reviews(product, ratings)
    body = client.get(f"/products/{product.id}").json()
    assert body["average_rating"] == average
    assert body["review_count"] == len(ratings)


def test_no_reviews(client, make_product) -> None:
    product = make_product()
    body = client.get(f"/products/{product.id}").json()
    assert body["average_rating"] is None
    assert body["review_count"] == 0


def test_list_includes_stats(client, make_product, add_reviews) -> None:
    rated = make_product()
    unrated = make_product()
    add_reviews(rated, [3, 5])
    items = {p["id"]: p for p in client.get("/products").json()["items"]}
    assert (items[rated.id]["average_rating"], items[rated.id]["review_count"]) == (4.0, 2)
    assert (items[unrated.id]["average_rating"], items[unrated.id]["review_count"]) == (None, 0)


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


def test_list_uses_constant_queries(client, app, make_product, add_reviews) -> None:
    for i in range(20):
        add_reviews(make_product(), [1 + i % 5, 5])
    with count_queries(app) as statements:
        items = client.get("/products", params={"size": 20}).json()["items"]
    assert len(items) == 20
    assert all(p["review_count"] == 2 for p in items)
    assert len(statements) <= 5, statements
