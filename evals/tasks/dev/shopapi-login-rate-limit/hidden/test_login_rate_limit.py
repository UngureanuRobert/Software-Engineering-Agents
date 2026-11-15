from __future__ import annotations

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.conftest import PASSWORD


def attempt(client: TestClient, email: str, password: str = PASSWORD):
    return client.post("/auth/login", json={"email": email, "password": password})


def test_five_attempts_then_429(client, customer, frozen_clock) -> None:
    for _ in range(5):
        assert attempt(client, customer.email, "wrong-password").status_code == 401
    limited = attempt(client, customer.email)
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    retry_after = int(limited.headers["Retry-After"])
    assert 1 <= retry_after <= 60


def test_successful_logins_count_too(client, customer, frozen_clock) -> None:
    for _ in range(5):
        assert attempt(client, customer.email).status_code == 200
    assert attempt(client, customer.email).status_code == 429


def test_retry_after_counts_down(client, customer, frozen_clock) -> None:
    for _ in range(5):
        attempt(client, customer.email, "wrong-password")
    frozen_clock.advance(20)
    limited = attempt(client, customer.email)
    assert limited.status_code == 429
    assert limited.headers["Retry-After"] == "40"
    frozen_clock.advance(39.5)
    assert attempt(client, customer.email).headers["Retry-After"] == "1"


def test_window_resets(client, customer, frozen_clock) -> None:
    for _ in range(5):
        attempt(client, customer.email, "wrong-password")
    assert attempt(client, customer.email).status_code == 429
    frozen_clock.advance(61)
    assert attempt(client, customer.email).status_code == 200


def test_other_clients_are_not_limited(app, customer, frozen_clock) -> None:
    with TestClient(app, client=("10.0.0.1", 40000)) as first, TestClient(app, client=("10.0.0.2", 40000)) as second:
        for _ in range(5):
            attempt(first, customer.email, "wrong-password")
        assert attempt(first, customer.email).status_code == 429
        assert attempt(second, customer.email).status_code == 200


def test_registration_is_not_limited(client, frozen_clock) -> None:
    for i in range(8):
        response = client.post("/auth/register", json={"email": f"new{i}@example.com", "password": PASSWORD})
        assert response.status_code == 201


def test_limiter_state_is_per_application(settings: Settings, customer, frozen_clock) -> None:
    with TestClient(create_app(settings)) as first:
        for _ in range(6):
            attempt(first, customer.email, "wrong-password")
        assert attempt(first, customer.email).status_code == 429
    with TestClient(create_app(settings)) as second:
        assert attempt(second, customer.email).status_code == 200
