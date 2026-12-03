from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ledgerlib import Customer, Invoice, LineItem, Money, aging_report


def make(status: str = "open") -> Invoice:
    # 300.00 EUR + 19 % VAT (DE) = 357.00 EUR, due 31 March 2026
    return Invoice(
        number="INV-500",
        customer=Customer(id="C-5", name="Delta GmbH", region="DE"),
        issue_date=date(2026, 3, 1),
        due_date=date(2026, 3, 31),
        currency="EUR",
        lines=[LineItem("Workshop", Decimal(1), Money.of("300.00", "EUR"))],
        status=status,
    )


def test_a_void_invoice_owes_nothing() -> None:
    inv = make()
    inv.void()
    assert inv.status == "void"
    assert inv.balance() == Money.zero("EUR")
    assert not inv.is_overdue(date(2026, 9, 1))
    assert aging_report([inv], date(2026, 9, 1)) == []


def test_an_invoice_with_a_payment_cannot_be_voided() -> None:
    inv = make()
    inv.record_payment(Money.of("100", "EUR"))
    with pytest.raises(ValueError):
        inv.void()
    assert inv.status == "open"
    assert inv.paid == Money.of("100", "EUR")
    assert inv.balance() == Money.of("257.00", "EUR")


def test_a_paid_invoice_cannot_be_voided() -> None:
    inv = make()
    inv.record_payment(Money.of("357.00", "EUR"))
    with pytest.raises(ValueError):
        inv.void()
    assert inv.status == "paid"


def test_voiding_twice_is_refused() -> None:
    inv = make()
    inv.void()
    with pytest.raises(ValueError):
        inv.void()
    assert inv.status == "void"
    created_void = make(status="void")
    with pytest.raises(ValueError):
        created_void.void()
