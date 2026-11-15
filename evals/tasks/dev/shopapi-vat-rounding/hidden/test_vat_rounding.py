from __future__ import annotations

import pytest

from app.services.pricing import CouponTerms, Line, compute_totals


@pytest.mark.parametrize(
    ("lines", "tax", "total"),
    [
        ([Line(1, 2, 1_000), Line(2, 1, 550)], 485, 3_035),
        ([Line(i, 1, 50) for i in range(1, 6)], 48, 298),
        ([Line(1, 3, 333)], 190, 1_189),
        ([Line(1, 1, 105), Line(2, 1, 105), Line(3, 1, 105)], 60, 375),
    ],
)
def test_vat_is_rounded_once(lines, tax: int, total: int) -> None:
    totals = compute_totals(lines, tax_rate_bps=1_900)
    assert totals.tax_cents == tax
    assert totals.total_cents == total


def test_split_cart_has_same_totals() -> None:
    whole = compute_totals([Line(1, 5, 50)], tax_rate_bps=1_900)
    split = compute_totals([Line(i, 1, 50) for i in range(1, 6)], tax_rate_bps=1_900)
    assert whole == split


def test_vat_after_discount() -> None:
    totals = compute_totals([Line(1, 1, 1_999), Line(2, 1, 1_001)], coupon=CouponTerms(percent_off=10), tax_rate_bps=1_900)
    assert (totals.discount_cents, totals.tax_cents, totals.total_cents) == (300, 513, 3_213)


def test_order_endpoint_uses_rounded_vat(client, auth_headers, make_product) -> None:
    notebook = make_product(price_cents=1_000)
    pen = make_product(price_cents=550)
    payload = {"items": [{"product_id": notebook.id, "quantity": 2}, {"product_id": pen.id, "quantity": 1}]}
    order = client.post("/orders", json=payload, headers=auth_headers).json()
    assert order["tax_cents"] == 485
    assert order["total_cents"] == 3_035
    invoice = client.get(f"/orders/{order['id']}/invoice", headers=auth_headers).text
    assert "VAT 19%: 4.85 EUR" in invoice
