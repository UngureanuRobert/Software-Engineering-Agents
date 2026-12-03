from __future__ import annotations

from datetime import date
from decimal import Decimal

from ledgerlib import Customer, Invoice, LineItem, Money, aging_report


def make(due: date, region: str = "DE") -> Invoice:
    return Invoice(
        number=f"INV-{due.isoformat()}",
        customer=Customer(id="C-7", name="Epsilon", region=region),
        issue_date=date(2026, 1, 2),
        due_date=due,
        currency="EUR",
        lines=[LineItem("Support", Decimal(1), Money.of("100", "EUR"), tax_code="zero")],
    )


def test_a_saturday_due_date_moves_to_monday() -> None:
    inv = make(date(2026, 3, 28))  # Saturday
    assert not inv.is_overdue(date(2026, 3, 30))  # Monday: still on time
    assert inv.days_overdue(date(2026, 3, 30)) == 0
    assert inv.is_overdue(date(2026, 3, 31))
    assert inv.days_overdue(date(2026, 3, 31)) == 1


def test_a_regional_holiday_moves_the_due_date() -> None:
    inv = make(date(2026, 7, 14), region="FR")  # Bastille Day, a Tuesday
    assert not inv.is_overdue(date(2026, 7, 15))
    assert inv.days_overdue(date(2026, 7, 16)) == 1
    german = make(date(2026, 7, 14), region="DE")  # an ordinary Tuesday in Germany
    assert german.is_overdue(date(2026, 7, 15))


def test_holidays_and_a_weekend_in_a_row() -> None:
    inv = make(date(2026, 12, 25))  # Friday, then 26 December (holiday, Saturday) and a Sunday
    assert not inv.is_overdue(date(2026, 12, 28))
    assert inv.days_overdue(date(2026, 12, 29)) == 1


def test_a_business_day_due_date_is_unchanged() -> None:
    inv = make(date(2026, 3, 31))  # Tuesday
    assert inv.days_overdue(date(2026, 4, 1)) == 1


def test_the_aging_report_counts_from_the_next_business_day() -> None:
    inv = make(date(2026, 3, 28))  # due in effect on Monday 30 March: 30 days late on 29 April, not 32
    rows = aging_report([inv], date(2026, 4, 29))
    assert [(row.bucket, row.invoices) for row in rows] == [("1-30", 1)]
