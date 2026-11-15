from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import PASSWORD


def test_register_creates_customer(client: TestClient) -> None:
    response = client.post(
        "/auth/register", json={"email": "bob@example.com", "password": PASSWORD, "full_name": "Bob"}
    )
    assert response.status_code == 201
    body = response.json()
    assert body["email"] == "bob@example.com"
    assert body["role"] == "customer"
    assert "password" not in str(body)


def test_register_rejects_duplicate_email(client: TestClient) -> None:
    client.post("/auth/register", json={"email": "bob@example.com", "password": PASSWORD})
    response = client.post("/auth/register", json={"email": "bob@example.com", "password": PASSWORD})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "email_taken"


def test_register_rejects_duplicate_email_case_insensitively(client: TestClient) -> None:
    client.post("/auth/register", json={"email": "Carol@Example.com", "password": PASSWORD})
    response = client.post("/auth/register", json={"email": "carol@example.COM ", "password": PASSWORD})
    assert response.status_code == 409


def test_register_rejects_short_password(client: TestClient) -> None:
    response = client.post("/auth/register", json={"email": "bob@example.com", "password": "short"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"


def test_register_rejects_invalid_email(client: TestClient) -> None:
    response = client.post("/auth/register", json={"email": "not-an-email", "password": PASSWORD})
    assert response.status_code == 422


def test_login_returns_token(client: TestClient, customer) -> None:
    response = client.post("/auth/login", json={"email": customer.email, "password": PASSWORD})
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 3600
    assert body["access_token"].count(".") == 1


def test_login_wrong_password(client: TestClient, customer) -> None:
    response = client.post("/auth/login", json={"email": customer.email, "password": "wrong-password"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_login_unknown_user(client: TestClient) -> None:
    response = client.post("/auth/login", json={"email": "ghost@example.com", "password": PASSWORD})
    assert response.status_code == 401


def test_login_inactive_user(client: TestClient, make_user) -> None:
    user = make_user("sleepy@example.com", is_active=False)
    response = client.post("/auth/login", json={"email": user.email, "password": PASSWORD})
    assert response.status_code == 401


def test_me_requires_token(client: TestClient) -> None:
    assert client.get("/auth/me").status_code == 401


def test_me_returns_current_user(client: TestClient, auth_headers, customer) -> None:
    response = client.get("/auth/me", headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["id"] == customer.id


def test_token_expires(client: TestClient, customer, login, frozen_clock) -> None:
    headers = login(customer.email)
    frozen_clock.advance(3599)
    assert client.get("/auth/me", headers=headers).status_code == 200
    frozen_clock.advance(2)
    assert client.get("/auth/me", headers=headers).status_code == 401


def test_tampered_token_rejected(client: TestClient, auth_headers) -> None:
    token = auth_headers["Authorization"].removeprefix("Bearer ")
    body, signature = token.split(".")
    tampered = {"Authorization": f"Bearer {body}x.{signature}"}
    assert client.get("/auth/me", headers=tampered).status_code == 401
