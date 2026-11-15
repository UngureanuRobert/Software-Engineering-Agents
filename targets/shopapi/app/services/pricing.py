"""Order pricing: line subtotals, coupon discounts and VAT.

All amounts are integer cents. Rounding happens once per amount (discount, tax), half-up, never per line.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal


@dataclass(frozen=True)
class Line:
    product_id: int
    quantity: int
    unit_price_cents: int

    @property
    def total_cents(self) -> int:
        return self.quantity * self.unit_price_cents


@dataclass(frozen=True)
class CouponTerms:
    percent_off: int = 0
    amount_off_cents: int = 0


@dataclass(frozen=True)
class Totals:
    subtotal_cents: int
    discount_cents: int
    tax_cents: int
    total_cents: int


def round_half_up(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def subtotal(lines: Iterable[Line]) -> int:
    return sum(line.total_cents for line in lines)


def discount_for(terms: CouponTerms | None, subtotal_cents: int) -> int:
    """Percentage first, then the fixed amount; never more than the subtotal."""
    if terms is None:
        return 0
    percent_part = round_half_up(Decimal(subtotal_cents) * terms.percent_off / 100)
    return min(subtotal_cents, percent_part + terms.amount_off_cents)


def tax_for(taxable_cents: int, rate_bps: int) -> int:
    return round_half_up(Decimal(taxable_cents) * rate_bps / 10_000)


def compute_totals(lines: Iterable[Line], *, coupon: CouponTerms | None = None, tax_rate_bps: int) -> Totals:
    lines = list(lines)
    sub = subtotal(lines)
    discount = discount_for(coupon, sub)
    taxable = sub - discount
    tax = tax_for(taxable, tax_rate_bps)
    return Totals(subtotal_cents=sub, discount_cents=discount, tax_cents=tax, total_cents=taxable + tax)


def format_cents(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100}.{cents % 100:02d}"
