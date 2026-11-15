from __future__ import annotations

from fastapi.testclient import TestClient


def place(client: TestClient, headers, product_id: int, quantity: int = 1) -> dict:
    payload = {"items": [{"product_id": product_id, "quantity": quantity}]}
    return client.post("/orders", json=payload, headers=headers).json()


def test_sales_report(client: TestClient, auth_headers, admin_headers, make_product, frozen_clock) -> None:
    product = make_product(price_cents=1_000, stock=50)
    first = place(client, auth_headers, product.id)
    frozen_clock.advance(86_400)
    place(client, auth_headers, product.id, 2)
    cancelled = place(client, auth_headers, product.id, 3)
    client.post(f"/orders/{cancelled['id']}/cancel", headers=auth_headers)

    response = client.get(
        "/admin/reports/sales", params={"start": "2026-03-01", "end": "2026-03-05"}, headers=admin_headers
    )
    assert response.status_code == 200
    report = response.json()
    assert report["orders"] == 2
    assert report["revenue_cents"] == first["total_cents"] + 2_380
    assert [d["day"] for d in report["days"]] == ["2026-03-02", "2026-03-03"]


def test_report_bounds(client: TestClient, admin_headers) -> None:
    backwards = client.get(
        "/admin/reports/sales", params={"start": "2026-03-05", "end": "2026-03-01"}, headers=admin_headers
    )
    assert backwards.status_code == 422
    too_long = client.get(
        "/admin/reports/sales", params={"start": "2025-01-01", "end": "2026-03-01"}, headers=admin_headers
    )
    assert too_long.status_code == 422


def test_report_is_admin_only(client: TestClient, auth_headers) -> None:
    response = client.get(
        "/admin/reports/sales", params={"start": "2026-03-01", "end": "2026-03-02"}, headers=auth_headers
    )
    assert response.status_code == 403
