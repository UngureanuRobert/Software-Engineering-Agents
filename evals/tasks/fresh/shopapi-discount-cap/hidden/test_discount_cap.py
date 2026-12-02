from __future__ import annotations

from app.services.pricing import CouponTerms, Line, compute_totals, discount_for


def test_a_fixed_discount_never_exceeds_the_subtotal() -> None:
    totals = compute_totals([Line(1, 1, 1_500)], coupon=CouponTerms(amount_off_cents=2_000), tax_rate_bps=1_900)
    assert (totals.discount_cents, totals.tax_cents, totals.total_cents) == (1_500, 0, 0)


def test_percentage_and_fixed_together_are_capped() -> None:
    assert discount_for(CouponTerms(percent_off=60, amount_off_cents=800), 1_000) == 1_000
    assert discount_for(CouponTerms(percent_off=100, amount_off_cents=1), 2_500) == 2_500


def test_smaller_discounts_are_unchanged() -> None:
    assert discount_for(CouponTerms(percent_off=10, amount_off_cents=100), 2_005) == 301
    assert discount_for(CouponTerms(amount_off_cents=1_500), 1_500) == 1_500


def test_the_order_total_is_never_negative(client, admin_headers, auth_headers, make_product) -> None:
    coupon = {"code": "WELCOME20", "amount_off_cents": 2_000}
    assert client.post("/coupons", json=coupon, headers=admin_headers).status_code == 201
    product = make_product(price_cents=1_500, stock=3)
    payload = {"items": [{"product_id": product.id, "quantity": 1}], "coupon_code": "WELCOME20"}
    body = client.post("/orders", json=payload, headers=auth_headers).json()
    assert (body["discount_cents"], body["tax_cents"], body["total_cents"]) == (1_500, 0, 0)
