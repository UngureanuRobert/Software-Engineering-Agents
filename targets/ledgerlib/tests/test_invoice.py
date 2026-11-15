from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ledgerlib import CurrencyMismatch, Customer, InvalidAmount, Invoice, LineItem, Money, UnknownTaxRule


def invoice(customer: Customer, *lines: LineItem, currency: str = "EUR") -> Invoice:
    return Invoice(
        number="INV-1",
        customer=customer,
        issue_date=date(2026, 3, 1),
        due_date=date(2026, 3, 31),
        currency=currency,
        lines=list(lines),
    )


def test_line_net_with_discount() -> None:
    line = LineItem("Consulting", Decimal("3"), Money.of("120.00", "EUR"), discount_pct=Decimal("10"))
    assert line.net() == Money.of("324.000", "EUR")


@pytest.mark.parametrize(("quantity", "discount"), [(Decimal(0), Decimal(0)), (Decimal(1), Decimal(101))])
def test_line_validation(quantity: Decimal, discount: Decimal) -> None:
    with pytest.raises(InvalidAmount):
        LineItem("x", quantity, Money.of("1", "EUR"), discount_pct=discount)


def test_totals_with_two_tax_codes(customer: Customer) -> None:
    inv = invoice(
        customer,
        LineItem("Laptop", Decimal(1), Money.of("999.99", "EUR")),
        LineItem("Book", Decimal(2), Money.of("19.95", "EUR"), tax_code="reduced"),
    )
    assert inv.subtotal() == Money.of("1039.89", "EUR")
    assert inv.tax_by_code() == {"standard": Money.of("190.00", "EUR"), "reduced": Money.of("2.79", "EUR")}
    assert inv.total() == Money.of("1232.68", "EUR")


def test_tax_is_rounded_per_code_not_per_line(customer: Customer) -> None:
    clips = invoice(customer, *[LineItem(f"clip {i}", Decimal(1), Money.of("0.03", "EUR")) for i in range(5)])
    # 0.15 * 0.19 = 0.0285 -> 0.03; rounding every line (0.0057 -> 0.01) would give 0.05
    assert clips.tax_total() == Money.of("0.03", "EUR")


def test_exempt_customer_pays_no_vat() -> None:
    exempt = Customer(id="C-2", name="Muster AG", region="DE", tax_exempt=True)
    inv = invoice(exempt, LineItem("Service", Decimal(1), Money.of("500", "EUR")))
    assert inv.tax_total() == Money.of("0", "EUR")
    assert inv.total() == Money.of("500.00", "EUR")


def test_exemption_only_inside_the_eu() -> None:
    swiss = Customer(id="C-3", name="Berg AG", region="CH", tax_exempt=True)
    inv = invoice(swiss, LineItem("Service", Decimal(1), Money.of("100", "CHF")), currency="CHF")
    assert inv.tax_total() == Money.of("8.10", "CHF")


def test_unknown_tax_code(customer: Customer) -> None:
    inv = invoice(customer, LineItem("Thing", Decimal(1), Money.of("1", "EUR"), tax_code="luxury"))
    with pytest.raises(UnknownTaxRule):
        inv.total()


def test_line_currency_must_match(customer: Customer) -> None:
    with pytest.raises(CurrencyMismatch):
        invoice(customer, LineItem("Thing", Decimal(1), Money.of("1", "USD")))


def test_due_date_after_issue_date(customer: Customer) -> None:
    with pytest.raises(ValueError):
        Invoice(number="X", customer=customer, issue_date=date(2026, 3, 2), due_date=date(2026, 3, 1), currency="EUR")


def test_payments_and_balance(customer: Customer) -> None:
    inv = invoice(customer, LineItem("Service", Decimal(1), Money.of("100", "EUR")))
    inv.record_payment(Money.of("50", "EUR"))
    assert inv.balance() == Money.of("69.00", "EUR")
    assert inv.status == "open"
    inv.record_payment(Money.of("69", "EUR"))
    assert inv.status == "paid"


def test_overdue(customer: Customer) -> None:
    inv = invoice(customer, LineItem("Service", Decimal(1), Money.of("100", "EUR")))
    assert not inv.is_overdue(date(2026, 3, 31))
    assert inv.is_overdue(date(2026, 4, 1))
    assert inv.days_overdue(date(2026, 4, 10)) == 10
    assert inv.days_overdue(date(2026, 3, 10)) == 0
