from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ledgerlib import Customer, InvalidAmount, Invoice, LineItem, Money


def make(status: str = "open") -> Invoice:
    # 2 x 250.00 EUR + 19 % VAT (RO) = 595.00 EUR
    return Invoice(
        number="INV-77",
        customer=Customer(id="C-9", name="Beta SRL", region="RO"),
        issue_date=date(2026, 4, 1),
        due_date=date(2026, 4, 30),
        currency="EUR",
        lines=[LineItem("Audit", Decimal(2), Money.of("250.00", "EUR"))],
        status=status,
    )


def test_payment_above_the_balance_is_rejected_and_changes_nothing() -> None:
    inv = make()
    with pytest.raises(InvalidAmount):
        inv.record_payment(Money.of("595.01", "EUR"))
    assert inv.paid == Money.zero("EUR")
    assert inv.status == "open"
    assert inv.balance() == Money.of("595.00", "EUR")


def test_a_later_payment_cannot_exceed_what_is_left() -> None:
    inv = make()
    inv.record_payment(Money.of("500", "EUR"))
    with pytest.raises(InvalidAmount):
        inv.record_payment(Money.of("100", "EUR"))
    assert inv.paid == Money.of("500", "EUR")
    assert inv.status == "open"
    inv.record_payment(Money.of("95.00", "EUR"))
    assert inv.status == "paid"
    assert inv.balance().is_zero()


def test_exact_payment_marks_the_invoice_paid() -> None:
    inv = make()
    inv.record_payment(Money.of("595.00", "EUR"))
    assert inv.status == "paid"


@pytest.mark.parametrize("amount", ["0", "-10.00"])
def test_payment_must_be_positive(amount: str) -> None:
    inv = make()
    with pytest.raises(InvalidAmount):
        inv.record_payment(Money.of(amount, "EUR"))
    assert inv.paid == Money.zero("EUR")
    assert inv.status == "open"


def test_void_invoice_takes_no_payment() -> None:
    inv = make(status="void")
    with pytest.raises(ValueError):
        inv.record_payment(Money.of("10", "EUR"))
    assert inv.paid == Money.zero("EUR")
    assert inv.status == "void"
