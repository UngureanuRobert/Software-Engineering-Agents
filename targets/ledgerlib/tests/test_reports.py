from __future__ import annotations

from datetime import date

from ledgerlib import Money, Transaction, aging_report, monthly_summary, render_monthly_summary
from ledgerlib.formatting import format_money
from ledgerlib.reports import AgingRow


def test_aging_report(make_invoice) -> None:
    as_of = date(2026, 6, 15)
    invoices = [
        make_invoice("100", due_date=date(2026, 6, 30)),  # current
        make_invoice("200", due_date=date(2026, 6, 1)),  # 14 days
        make_invoice("50", due_date=date(2026, 5, 31)),  # 15 days
        make_invoice("300", due_date=date(2026, 3, 31)),  # 76 days
        make_invoice("400", due_date=date(2026, 3, 1)),  # 106 days
        make_invoice("999", due_date=date(2026, 3, 1), status="paid"),
        make_invoice("70", currency="USD", due_date=date(2026, 6, 1)),
    ]
    assert aging_report(invoices, as_of) == [
        AgingRow("EUR", "current", 1, Money.of("100", "EUR")),
        AgingRow("EUR", "1-30", 2, Money.of("250", "EUR")),
        AgingRow("EUR", "61-90", 1, Money.of("300", "EUR")),
        AgingRow("EUR", "90+", 1, Money.of("400", "EUR")),
        AgingRow("USD", "1-30", 1, Money.of("70", "USD")),
    ]


def test_aging_skips_settled_invoices(make_invoice) -> None:
    inv = make_invoice("100", due_date=date(2026, 3, 1))
    inv.record_payment(Money.of("100", "EUR"))
    assert aging_report([inv], date(2026, 6, 1)) == []


def tx(day: date, amount: str, currency: str = "EUR") -> Transaction:
    return Transaction(f"T{day}{amount}", day, Money.of(amount, currency))


def test_monthly_summary() -> None:
    rows = monthly_summary(
        [
            tx(date(2026, 3, 2), "100"),
            tx(date(2026, 3, 9), "-30"),
            tx(date(2026, 3, 30), "50"),
            tx(date(2026, 4, 1), "-10"),
            tx(date(2026, 3, 3), "5", "USD"),
        ]
    )
    assert [(r.month, r.currency, r.transactions) for r in rows] == [
        ("2026-03", "EUR", 3),
        ("2026-03", "USD", 1),
        ("2026-04", "EUR", 1),
    ]
    march = rows[0]
    assert march.inflow == Money.of("150", "EUR")
    assert march.outflow == Money.of("-30", "EUR")
    assert march.net == Money.of("120", "EUR")


def test_render_monthly_summary() -> None:
    text = render_monthly_summary(monthly_summary([tx(date(2026, 3, 2), "1234.5"), tx(date(2026, 3, 3), "-34.5")]))
    lines = text.splitlines()
    assert lines[0].split() == ["Month", "Currency", "Count", "In", "Out", "Net"]
    assert set(lines[1]) == {"-", " "}
    assert lines[2].split() == ["2026-03", "EUR", "2", "€1,234.50", "-€34.50", "€1,200.00"]


def test_format_money() -> None:
    assert format_money(Money.of("-1234.5", "EUR")) == "-€1,234.50"
    assert format_money(Money.of("1234.5", "JPY")) == "¥1,235"
    assert format_money(Money.of("1.2345", "BHD"), symbol=False) == "BHD 1.235"
