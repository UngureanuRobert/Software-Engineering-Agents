from __future__ import annotations

import importlib
from pathlib import Path

import pytest

LAYOUT = {
    "money": ["round_half_up", "format_cents"],
    "discounts": ["CouponTerms", "discount_for"],
    "taxes": ["tax_for"],
    "totals": ["Line", "Totals", "subtotal", "compute_totals"],
}


def test_is_a_package() -> None:
    pricing = importlib.import_module("app.services.pricing")
    assert Path(pricing.__file__).name == "__init__.py"
    assert not (Path(pricing.__file__).parents[1] / "pricing.py").exists()


@pytest.mark.parametrize(("module", "names"), LAYOUT.items())
def test_names_live_in_their_modules(module: str, names: list[str]) -> None:
    sub = importlib.import_module(f"app.services.pricing.{module}")
    pricing = importlib.import_module("app.services.pricing")
    for name in names:
        obj = getattr(sub, name)
        assert getattr(obj, "__module__", f"app.services.pricing.{module}") == f"app.services.pricing.{module}"
        assert getattr(pricing, name) is obj


def test_behaviour_unchanged() -> None:
    from app.services.pricing import CouponTerms, Line, compute_totals, discount_for, format_cents, round_half_up, tax_for

    totals = compute_totals([Line(1, 2, 1_000), Line(2, 1, 550)], coupon=CouponTerms(percent_off=10), tax_rate_bps=1_900)
    assert (totals.subtotal_cents, totals.discount_cents, totals.tax_cents, totals.total_cents) == (2_550, 255, 436, 2_731)
    assert discount_for(CouponTerms(amount_off_cents=5_000), 3_000) == 3_000
    assert tax_for(4_748, 1_900) == 902
    assert format_cents(-250) == "-2.50"
    from decimal import Decimal

    assert round_half_up(Decimal("2.5")) == 3


def test_callers_still_work(client, auth_headers, make_product) -> None:
    product = make_product(price_cents=1_999)
    order = client.post("/orders", json={"items": [{"product_id": product.id, "quantity": 2}]}, headers=auth_headers)
    assert order.status_code == 201
    assert order.json()["total_cents"] == 3_998 + 760
