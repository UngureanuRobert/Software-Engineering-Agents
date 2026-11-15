from __future__ import annotations

from fastapi.testclient import TestClient


def place(client: TestClient, headers, product_id: int) -> dict:
    payload = {"items": [{"product_id": product_id, "quantity": 2}]}
    return client.post("/orders", json=payload, headers=headers).json()


def test_order_invoice(client: TestClient, auth_headers, make_product) -> None:
    order = place(client, auth_headers, make_product(name="Notebook", price_cents=1_250).id)
    response = client.get(f"/orders/{order['id']}/invoice", headers=auth_headers)
    assert response.status_code == 200
    text = response.text
    assert text.startswith(f"INVOICE INV-{order['id']:06d}")
    assert "Notebook" in text
    assert "Subtotal: 25.00 EUR" in text
    assert "VAT 19%: 4.75 EUR" in text
    assert "Total: 29.75 EUR" in text


def test_download_generated_invoice(client: TestClient, auth_headers, make_product) -> None:
    order = place(client, auth_headers, make_product().id)
    client.get(f"/orders/{order['id']}/invoice", headers=auth_headers)
    name = f"INV-{order['id']:06d}.txt"
    response = client.get(f"/invoices/{name}", headers=auth_headers)
    assert response.status_code == 200
    assert response.headers["content-disposition"] == f'attachment; filename="{name}"'
    assert response.text.startswith("INVOICE")


def test_cannot_download_other_users_invoice(
    client: TestClient, auth_headers, make_user, login, make_product
) -> None:
    order = place(client, auth_headers, make_product().id)
    client.get(f"/orders/{order['id']}/invoice", headers=auth_headers)
    other = login(make_user("eve@example.com").email)
    assert client.get(f"/invoices/INV-{order['id']:06d}.txt", headers=other).status_code == 404


def test_unknown_invoice_name(client: TestClient, auth_headers) -> None:
    assert client.get("/invoices/report.pdf", headers=auth_headers).status_code == 404
