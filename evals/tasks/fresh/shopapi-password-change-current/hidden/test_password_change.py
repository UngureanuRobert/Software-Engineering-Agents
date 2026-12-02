from __future__ import annotations

from tests.conftest import PASSWORD

NEW = "a-much-longer-passphrase"


def can_login(client, email: str, password: str) -> bool:
    return client.post("/auth/login", json={"email": email, "password": password}).status_code == 200


def test_the_current_password_allows_the_change(client, auth_headers, customer) -> None:
    response = client.patch("/users/me", headers=auth_headers, json={"password": NEW, "current_password": PASSWORD})
    assert response.status_code == 200
    assert can_login(client, customer.email, NEW)
    assert not can_login(client, customer.email, PASSWORD)


def test_without_the_current_password_nothing_changes(client, auth_headers, customer) -> None:
    response = client.patch("/users/me", headers=auth_headers, json={"password": NEW})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "wrong_password"
    assert can_login(client, customer.email, PASSWORD)
    assert not can_login(client, customer.email, NEW)


def test_a_wrong_current_password_changes_nothing(client, auth_headers, customer) -> None:
    before = client.get(f"/users/{customer.id}", headers=auth_headers).json()["full_name"]
    response = client.patch(
        "/users/me",
        headers=auth_headers,
        json={"password": NEW, "current_password": "not-my-password", "full_name": "Mallory"},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "wrong_password"
    assert client.get(f"/users/{customer.id}", headers=auth_headers).json()["full_name"] == before
    assert can_login(client, customer.email, PASSWORD)


def test_the_name_alone_needs_no_password(client, auth_headers) -> None:
    response = client.patch("/users/me", headers=auth_headers, json={"full_name": "Alice B."})
    assert response.status_code == 200
    assert response.json()["full_name"] == "Alice B."
