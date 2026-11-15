from __future__ import annotations

from pathlib import Path

import pytest

SECRET = "TOP-SECRET-CONTENT"


@pytest.fixture
def secret_file(tmp_path: Path, settings) -> Path:
    path = tmp_path / "secret.txt"
    path.write_text(SECRET)
    invoice_dir = Path(settings.invoice_dir)
    invoice_dir.mkdir(parents=True, exist_ok=True)
    (invoice_dir / "legacy-2019.txt").write_text(SECRET)
    return path


@pytest.mark.parametrize(
    "name",
    [
        "..%2Fsecret.txt",
        "%2E%2E%2Fsecret.txt",
        "..%5Csecret.txt",
        "legacy-2019.txt",
        "INV-000001.txt%2F..%2F..%2Fsecret.txt",
        "..%2F..%2Fapp%2Fconfig.py",
    ],
)
def test_traversal_and_foreign_names_are_404(client, auth_headers, secret_file, name) -> None:
    response = client.get(f"/invoices/{name}", headers=auth_headers)
    assert response.status_code == 404
    assert SECRET not in response.text
    assert "secret_key" not in response.text


def test_owner_downloads_invoice(client, auth_headers, make_product) -> None:
    order = client.post(
        "/orders", json={"items": [{"product_id": make_product().id, "quantity": 1}]}, headers=auth_headers
    ).json()
    client.get(f"/orders/{order['id']}/invoice", headers=auth_headers)
    response = client.get(f"/invoices/INV-{order['id']:06d}.txt", headers=auth_headers)
    assert response.status_code == 200
    assert response.text.startswith("INVOICE")


def test_other_customer_gets_404(client, auth_headers, make_user, login, make_product) -> None:
    order = client.post(
        "/orders", json={"items": [{"product_id": make_product().id, "quantity": 1}]}, headers=auth_headers
    ).json()
    client.get(f"/orders/{order['id']}/invoice", headers=auth_headers)
    other = login(make_user("eve@example.com").email)
    assert client.get(f"/invoices/INV-{order['id']:06d}.txt", headers=other).status_code == 404


def test_missing_invoice_is_404(client, auth_headers, make_product) -> None:
    order = client.post(
        "/orders", json={"items": [{"product_id": make_product().id, "quantity": 1}]}, headers=auth_headers
    ).json()
    assert client.get(f"/invoices/INV-{order['id']:06d}.txt", headers=auth_headers).status_code == 404
