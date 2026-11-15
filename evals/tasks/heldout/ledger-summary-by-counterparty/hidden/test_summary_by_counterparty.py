from __future__ import annotations

from datetime import date

from ledgerlib import Money, Transaction, monthly_summary
from ledgerlib.reports import MonthRow


def tx(day: date, amount: str, counterparty: str, currency: str = "EUR") -> Transaction:
    return Transaction(f"T{day}{amount}{counterparty}", day, Money.of(amount, currency), "x", counterparty)


DATA = [
    tx(date(2026, 3, 2), "100", "Acme"),
    tx(date(2026, 3, 5), "-30", " Acme "),
    tx(date(2026, 3, 9), "50", "Beta"),
    tx(date(2026, 3, 9), "7", ""),
    tx(date(2026, 4, 1), "-10", "Acme"),
    tx(date(2026, 3, 3), "5", "Acme", "USD"),
]


def test_grouped_by_counterparty() -> None:
    rows = monthly_summary(DATA, by_counterparty=True)
    assert [(r.month, r.currency, r.counterparty, r.transactions) for r in rows] == [
        ("2026-03", "EUR", "", 1),
        ("2026-03", "EUR", "Acme", 2),
        ("2026-03", "EUR", "Beta", 1),
        ("2026-03", "USD", "Acme", 1),
        ("2026-04", "EUR", "Acme", 1),
    ]
    acme = rows[1]
    assert (acme.inflow, acme.outflow, acme.net) == (Money.of("100", "EUR"), Money.of("-30", "EUR"), Money.of("70", "EUR"))


def test_default_unchanged() -> None:
    rows = monthly_summary(DATA)
    assert [(r.month, r.currency, r.counterparty, r.transactions) for r in rows] == [
        ("2026-03", "EUR", "", 4),
        ("2026-03", "USD", "", 1),
        ("2026-04", "EUR", "", 1),
    ]


def test_month_row_backwards_compatible() -> None:
    row = MonthRow("2026-03", "EUR", 1, Money.of("1", "EUR"), Money.of("0", "EUR"))
    assert row.counterparty == ""
    assert row.net == Money.of("1", "EUR")
