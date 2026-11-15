from __future__ import annotations

import pytest

from app import clock
from tests.conftest import PASSWORD

NEW_PASSWORD = "an-entirely-new-password"


@pytest.fixture
def token_for(app, settings):
    from app.services.password_reset import create_reset_token

    def _token(email: str) -> str | None:
        with app.state.db.session() as session:
            return create_reset_token(session, email, settings=settings, now=clock.now())

    return _token


def confirm(client, token: str, password: str = NEW_PASSWORD):
    return client.post("/auth/password-reset/confirm", json={"token": token, "new_password": password})


def test_request_does_not_reveal_accounts(client, customer) -> None:
    known = client.post("/auth/password-reset/request", json={"email": customer.email})
    unknown = client.post("/auth/password-reset/request", json={"email": "nobody@example.com"})
    assert known.status_code == unknown.status_code == 202
    assert known.content == unknown.content


def test_token_only_for_active_accounts(token_for, customer, make_user) -> None:
    assert token_for(customer.email)
    assert token_for("nobody@example.com") is None
    sleeper = make_user("sleeper@example.com", is_active=False)
    assert token_for(sleeper.email) is None


def test_reset_changes_password(client, token_for, customer) -> None:
    response = confirm(client, token_for(customer.email))
    assert response.status_code == 204
    assert client.post("/auth/login", json={"email": customer.email, "password": PASSWORD}).status_code == 401
    assert client.post("/auth/login", json={"email": customer.email, "password": NEW_PASSWORD}).status_code == 200


def test_token_is_single_use(client, token_for, customer) -> None:
    token = token_for(customer.email)
    assert confirm(client, token).status_code == 204
    again = confirm(client, token, "yet-another-password")
    assert again.status_code == 400
    assert again.json()["error"]["code"] == "invalid_token"


def test_token_dies_when_password_changes(client, token_for, customer, auth_headers) -> None:
    token = token_for(customer.email)
    assert client.patch("/users/me", json={"password": "changed-elsewhere-123"}, headers=auth_headers).status_code == 200
    assert confirm(client, token).status_code == 400


def test_token_expires_after_30_minutes(client, token_for, customer, frozen_clock) -> None:
    token = token_for(customer.email)
    frozen_clock.advance(29 * 60)
    still_valid = token_for(customer.email)
    frozen_clock.advance(61)
    response = confirm(client, token)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_token"
    assert confirm(client, still_valid).status_code == 204


@pytest.mark.parametrize("token", ["", "garbage", "a.b", "x" * 300])
def test_garbage_tokens(client, customer, token) -> None:
    response = confirm(client, token)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_token"


def test_short_password_rejected(client, token_for, customer) -> None:
    assert confirm(client, token_for(customer.email), "short").status_code == 422


def test_tokens_are_not_interchangeable(client, token_for, customer, auth_headers) -> None:
    access = auth_headers["Authorization"].removeprefix("Bearer ")
    assert confirm(client, access).status_code == 400
    reset = token_for(customer.email)
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {reset}"}).status_code == 401
