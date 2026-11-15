from __future__ import annotations

from fastapi.testclient import TestClient


def test_admin_lists_users(client: TestClient, admin_headers, customer) -> None:
    response = client.get("/users", headers=admin_headers)
    assert response.status_code == 200
    emails = [u["email"] for u in response.json()["items"]]
    assert customer.email in emails
    assert response.json()["total"] == 2


def test_customer_cannot_list_users(client: TestClient, auth_headers) -> None:
    response = client.get("/users", headers=auth_headers)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"


def test_user_reads_own_profile(client: TestClient, auth_headers, customer) -> None:
    assert client.get(f"/users/{customer.id}", headers=auth_headers).status_code == 200


def test_user_cannot_read_other_profile(client: TestClient, auth_headers, make_user) -> None:
    other = make_user("other@example.com")
    assert client.get(f"/users/{other.id}", headers=auth_headers).status_code == 404


def test_update_me(client: TestClient, auth_headers) -> None:
    response = client.patch("/users/me", headers=auth_headers, json={"full_name": "  Alice Smith "})
    assert response.status_code == 200
    assert response.json()["full_name"] == "Alice Smith"


def test_change_password(client: TestClient, auth_headers, customer) -> None:
    response = client.patch("/users/me", headers=auth_headers, json={"password": "a-brand-new-password"})
    assert response.status_code == 200
    login = client.post("/auth/login", json={"email": customer.email, "password": "a-brand-new-password"})
    assert login.status_code == 200


def test_admin_deactivates_user(client: TestClient, admin_headers, customer) -> None:
    response = client.post(f"/users/{customer.id}/deactivate", headers=admin_headers)
    assert response.status_code == 200
    assert response.json()["is_active"] is False


def test_admin_cannot_deactivate_self(client: TestClient, admin_headers, admin) -> None:
    assert client.post(f"/users/{admin.id}/deactivate", headers=admin_headers).status_code == 409
