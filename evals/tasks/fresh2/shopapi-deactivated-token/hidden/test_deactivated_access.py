from __future__ import annotations


def test_a_deactivated_customer_is_rejected_everywhere(
    client, admin_headers, auth_headers, customer, make_product
) -> None:
    product = make_product(stock=5)
    payload = {"items": [{"product_id": product.id, "quantity": 1}]}
    assert client.post("/orders", json=payload, headers=auth_headers).status_code == 201
    assert client.post(f"/users/{customer.id}/deactivate", headers=admin_headers).status_code == 200
    assert client.post("/orders", json=payload, headers=auth_headers).status_code == 401
    assert client.get("/orders", headers=auth_headers).status_code == 401
    assert client.patch("/users/me", json={"full_name": "Still Here"}, headers=auth_headers).status_code == 401
    assert client.get(f"/users/{customer.id}", headers=auth_headers).status_code == 401


def test_a_deactivated_administrator_loses_the_admin_endpoints(client, admin_headers, make_user, login) -> None:
    second = make_user("second-admin@example.com", role="admin")
    second_headers = login(second.email)
    assert client.get("/users", headers=second_headers).status_code == 200
    assert client.post(f"/users/{second.id}/deactivate", headers=admin_headers).status_code == 200
    assert client.get("/users", headers=second_headers).status_code == 401


def test_active_accounts_are_not_affected(client, admin_headers, auth_headers, make_user) -> None:
    other = make_user("other@example.com")
    client.post(f"/users/{other.id}/deactivate", headers=admin_headers)
    assert client.get("/orders", headers=auth_headers).status_code == 200
    assert client.get("/users", headers=admin_headers).status_code == 200
