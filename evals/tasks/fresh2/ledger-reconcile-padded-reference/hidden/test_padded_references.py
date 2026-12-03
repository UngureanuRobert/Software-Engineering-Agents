from __future__ import annotations

from datetime import date
from decimal import Decimal

from ledgerlib import Customer, Invoice, LineItem, Match, Money, reconcile
from ledgerlib.transactions import Transaction


def invoice(number: str, amount: str, issued: date) -> Invoice:
    return Invoice(
        number=number,
        customer=Customer(id="C-3", name="Gamma BV", region="NL"),
        issue_date=issued,
        due_date=date(2026, 4, 30),
        currency="EUR",
        lines=[LineItem("Licence", Decimal(1), Money.of(amount, "EUR"), tax_code="zero")],
    )


def tx(tx_id: str, amount: str, reference: str) -> Transaction:
    return Transaction(tx_id, date(2026, 4, 10), Money.of(amount, "EUR"), "payment", "Gamma BV", reference)


def test_spaces_and_tabs_around_a_reference_are_ignored() -> None:
    inv = invoice("INV-2001", "150.00", date(2026, 4, 1))
    result = reconcile([tx("T1", "150.00", "  INV-2001 \t")], [inv])
    assert result.matches == [Match("T1", "INV-2001", "reference")]
    assert result.unmatched_transactions == [] and result.unmatched_invoices == []


def test_the_reference_wins_over_an_earlier_invoice_with_the_same_balance() -> None:
    first = invoice("INV-2001", "150.00", date(2026, 4, 1))
    second = invoice("INV-2002", "150.00", date(2026, 4, 2))
    result = reconcile([tx("T1", "150.00", "\tinv-2002  ")], [first, second])
    assert result.matches == [Match("T1", "INV-2002", "reference")]
    assert result.unmatched_invoices == ["INV-2001"]


def test_whitespace_inside_a_reference_still_counts() -> None:
    first = invoice("INV-2001", "150.00", date(2026, 4, 1))
    second = invoice("INV-2002", "150.00", date(2026, 4, 2))
    result = reconcile([tx("T1", "150.00", "INV 2002")], [first, second])
    assert result.matches == [Match("T1", "INV-2001", "amount")]
