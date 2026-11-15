from __future__ import annotations

import pytest

from app.services.pricing import CouponTerms, Line, compute_totals, discount_for, format_cents, tax_for


def test_totals_without_coupon() -> None:
    totals = compute_totals([Line(1, 2, 1_000), Line(2, 1, 550)], tax_rate_bps=1_900)
    assert totals.subtotal_cents == 2_550
    assert totals.discount_cents == 0
    assert totals.tax_cents == 485  # 484.5 rounds half-up
    assert totals.total_cents == 3_035


def test_percent_coupon() -> None:
    totals = compute_totals([Line(1, 1, 10_000)], coupon=CouponTerms(percent_off=15), tax_rate_bps=1_900)
    assert totals.discount_cents == 1_500
    assert totals.tax_cents == 1_615
    assert totals.total_cents == 10_115


def test_fixed_coupon_is_capped_at_subtotal() -> None:
    assert discount_for(CouponTerms(amount_off_cents=5_000), 3_000) == 3_000


def test_percent_and_fixed_coupon() -> None:
    assert discount_for(CouponTerms(percent_off=10, amount_off_cents=100), 2_005) == 201 + 100


@pytest.mark.parametrize(
    ("taxable", "expected"), [(0, 0), (1, 0), (3, 1), (50, 10), (4_748, 902), (2_550, 485)]
)
def test_tax_rounding(taxable: int, expected: int) -> None:
    assert tax_for(taxable, 1_900) == expected


@pytest.mark.parametrize(("cents", "text"), [(0, "0.00"), (5, "0.05"), (1_234, "12.34"), (-250, "-2.50")])
def test_format_cents(cents: int, text: str) -> None:
    assert format_cents(cents) == text
