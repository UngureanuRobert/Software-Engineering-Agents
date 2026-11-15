from __future__ import annotations

from datetime import date

import pytest

from ledgerlib import Money, Transaction, monthly_summary, render_monthly_summary
from ledgerlib.formatting import format_money


@pytest.mark.parametrize(
    ("amount", "currency", "symbol", "expected"),
    [
        ("1234.5", "JPY", True, "¥1,235"),
        ("-1234.4", "JPY", True, "-¥1,234"),
        ("1.2345", "BHD", True, "BD 1.235"),
        ("1.2345", "BHD", False, "BHD 1.235"),
        ("-1234.5", "EUR", True, "-€1,234.50"),
        ("0.005", "USD", False, "USD 0.01"),
    ],
)
def test_minor_units(amount: str, currency: str, symbol: bool, expected: str) -> None:
    assert format_money(Money.of(amount, currency), symbol=symbol) == expected


def test_reports_use_minor_units() -> None:
    rows = monthly_summary([Transaction("T1", date(2026, 3, 2), Money.of("5000", "JPY"))])
    assert render_monthly_summary(rows).splitlines()[2].split()[3] == "¥5,000"
