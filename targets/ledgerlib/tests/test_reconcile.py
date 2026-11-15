from __future__ import annotations

from datetime import date

from ledgerlib import Match, Money, Transaction, reconcile


def tx(id: str, amount: str, day: date = date(2026, 3, 10), reference: str = "") -> Transaction:
    return Transaction(id, day, Money.of(amount, "EUR"), "payment", "someone", reference)


def test_match_by_reference(make_invoice) -> None:
    inv = make_invoice("100", number="INV-0042")
    result = reconcile([tx("T1", "100", reference=" inv-0042 ")], [inv])
    assert result.matches == [Match("T1", "INV-0042", "reference")]
    assert result.unmatched_invoices == []


def test_reference_with_wrong_amount_falls_back_to_amount(make_invoice) -> None:
    first = make_invoice("100", number="INV-1")
    second = make_invoice("80", number="INV-2")
    result = reconcile([tx("T1", "80", reference="INV-1")], [first, second])
    assert result.matches == [Match("T1", "INV-2", "amount")]
    assert result.unmatched_invoices == ["INV-1"]


def test_amount_match_prefers_oldest_invoice(make_invoice) -> None:
    newer = make_invoice("100", number="INV-2", issue_date=date(2026, 3, 5))
    older = make_invoice("100", number="INV-1", issue_date=date(2026, 3, 1))
    result = reconcile([tx("T1", "100")], [newer, older])
    assert result.matches == [Match("T1", "INV-1", "amount")]


def test_amount_match_respects_window(make_invoice) -> None:
    inv = make_invoice("100", issue_date=date(2026, 3, 1), due_date=date(2026, 3, 31))
    too_early = tx("T1", "100", day=date(2026, 2, 28))
    too_late = tx("T2", "100", day=date(2026, 4, 11))
    in_window = tx("T3", "100", day=date(2026, 4, 10))
    result = reconcile([too_early, too_late, in_window], [inv])
    assert [m.transaction_id for m in result.matches] == ["T3"]
    assert result.unmatched_transactions == ["T1", "T2"]


def test_each_invoice_matched_once(make_invoice) -> None:
    inv = make_invoice("100")
    result = reconcile([tx("T1", "100"), tx("T2", "100")], [inv])
    assert len(result.matches) == 1
    assert result.unmatched_transactions == ["T2"]


def test_outgoing_and_paid_are_ignored(make_invoice) -> None:
    paid = make_invoice("100", number="INV-1", status="paid")
    result = reconcile([tx("T1", "-100"), tx("T2", "100")], [paid])
    assert result.matches == []
    assert result.unmatched_transactions == ["T2"]
    assert result.unmatched_invoices == []
