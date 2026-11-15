from __future__ import annotations

from datetime import date, timedelta

import pytest

from ledgerlib import Money, aging_report

AS_OF = date(2026, 6, 15)


@pytest.fixture
def invoices(make_invoice):
    def due(days_overdue: int) -> date:
        return AS_OF - timedelta(days=days_overdue)

    return [
        make_invoice("100", due_date=AS_OF + timedelta(days=3)),  # current
        make_invoice("10", due_date=due(1), issue_date=date(2026, 1, 1)),
        make_invoice("20", due_date=due(15), issue_date=date(2026, 1, 1)),
        make_invoice("30", due_date=due(16), issue_date=date(2026, 1, 1)),
        make_invoice("40", due_date=due(45), issue_date=date(2026, 1, 1)),
        make_invoice("50", due_date=due(46), issue_date=date(2026, 1, 1)),
        make_invoice("60", due_date=due(120), issue_date=date(2026, 1, 1)),
        make_invoice("70", currency="USD", due_date=due(20), issue_date=date(2026, 1, 1)),
    ]


def summary(rows) -> list[tuple[str, str, int, Money]]:
    return [(r.currency, r.bucket, r.invoices, r.amount) for r in rows]


def test_default_buckets_unchanged(invoices) -> None:
    assert summary(aging_report(invoices, AS_OF)) == [
        ("EUR", "current", 1, Money.of("100", "EUR")),
        ("EUR", "1-30", 3, Money.of("60", "EUR")),
        ("EUR", "31-60", 2, Money.of("90", "EUR")),
        ("EUR", "90+", 1, Money.of("60", "EUR")),
        ("USD", "1-30", 1, Money.of("70", "USD")),
    ]
    assert aging_report(invoices, AS_OF) == aging_report(invoices, AS_OF, buckets=(30, 60, 90))


def test_custom_buckets(invoices) -> None:
    assert summary(aging_report(invoices, AS_OF, buckets=(15, 45))) == [
        ("EUR", "current", 1, Money.of("100", "EUR")),
        ("EUR", "1-15", 2, Money.of("30", "EUR")),
        ("EUR", "16-45", 2, Money.of("70", "EUR")),
        ("EUR", "45+", 2, Money.of("110", "EUR")),
        ("USD", "16-45", 1, Money.of("70", "USD")),
    ]


def test_single_bucket(invoices) -> None:
    rows = aging_report(invoices, AS_OF, buckets=[7])
    assert [(r.currency, r.bucket) for r in rows] == [("EUR", "current"), ("EUR", "1-7"), ("EUR", "7+"), ("USD", "7+")]


@pytest.mark.parametrize("buckets", [(), (30, 30), (60, 30), (0, 30), (-5,), (30.5,), ("30",)])
def test_invalid_buckets(invoices, buckets) -> None:
    with pytest.raises(ValueError):
        aging_report(invoices, AS_OF, buckets=buckets)
