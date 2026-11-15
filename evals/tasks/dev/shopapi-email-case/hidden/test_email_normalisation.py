from __future__ import annotations

from tests.conftest import PASSWORD


def test_register_rejects_duplicate_email_case_insensitively(client) -> None:
    client.post("/auth/register", json={"email": "Carol@Example.com", "password": PASSWORD})
    response = client.post("/auth/register", json={"email": "carol@example.COM ", "password": PASSWORD})
    assert response.status_code == 409


def test_email_is_stored_normalised(client) -> None:
    response = client.post("/auth/register", json={"email": "  Dave@Example.COM ", "password": PASSWORD})
    assert response.status_code == 201
    assert response.json()["email"] == "dave@example.com"


def test_login_ignores_case(client) -> None:
    client.post("/auth/register", json={"email": "Erin@Example.com", "password": PASSWORD})
    response = client.post("/auth/login", json={"email": "ERIN@example.com ", "password": PASSWORD})
    assert response.status_code == 200
