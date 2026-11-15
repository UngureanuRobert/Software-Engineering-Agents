from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import clock
from app.config import Settings
from app.main import create_app
from app.models import Product, User
from app.schemas import RegisterIn
from app.services import users

PASSWORD = "correct-horse-battery"
FROZEN_AT = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _reset_clock() -> Iterator[None]:
    yield
    clock.unfreeze()


@pytest.fixture
def frozen_clock() -> Iterator[Any]:
    """The app clock, frozen at FROZEN_AT; use frozen_clock.advance(seconds) to move it."""
    clock.freeze(FROZEN_AT)
    yield clock
    clock.unfreeze()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        secret_key="test-secret",
        password_iterations=1_000,
        invoice_dir=str(tmp_path / "invoices"),
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def db(app: FastAPI) -> Iterator[Session]:
    with app.state.db.session() as session:
        yield session


@pytest.fixture
def make_user(app: FastAPI, settings: Settings) -> Callable[..., User]:
    counter = iter(range(1, 10_000))

    def _make(
        email: str | None = None, *, role: str = "customer", password: str = PASSWORD, **extra: Any
    ) -> User:
        email = email or f"user{next(counter)}@example.com"
        with app.state.db.session() as session:
            user = users.register(
                session,
                RegisterIn(email=email, password=password, full_name=extra.get("full_name", "Test User")),
                settings=settings,
                now=clock.now(),
                role=role,
            )
            if extra.get("is_active") is False:
                user.is_active = False
        return user

    return _make


@pytest.fixture
def login(client: TestClient) -> Callable[..., dict[str, str]]:
    def _login(email: str, password: str = PASSWORD) -> dict[str, str]:
        response = client.post("/auth/login", json={"email": email, "password": password})
        assert response.status_code == 200, response.text
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    return _login


@pytest.fixture
def customer(make_user: Callable[..., User]) -> User:
    return make_user("alice@example.com")


@pytest.fixture
def auth_headers(customer: User, login: Callable[..., dict[str, str]]) -> dict[str, str]:
    return login(customer.email)


@pytest.fixture
def admin(make_user: Callable[..., User]) -> User:
    return make_user("admin@example.com", role="admin")


@pytest.fixture
def admin_headers(admin: User, login: Callable[..., dict[str, str]]) -> dict[str, str]:
    return login(admin.email)


@pytest.fixture
def make_product(app: FastAPI) -> Callable[..., Product]:
    counter = iter(range(1, 10_000))

    def _make(**fields: Any) -> Product:
        n = next(counter)
        values: dict[str, Any] = {
            "sku": f"SKU-{n:04d}",
            "name": f"Product {n}",
            "description": "",
            "category": "books",
            "price_cents": 1_000,
            "stock": 10,
            "is_active": True,
            "created_at": clock.now(),
        }
        values.update(fields)
        with app.state.db.session() as session:
            product = Product(**values)
            session.add(product)
            session.flush()
        return product

    return _make
