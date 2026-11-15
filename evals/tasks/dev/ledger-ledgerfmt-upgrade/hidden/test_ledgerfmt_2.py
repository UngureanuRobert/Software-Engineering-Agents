from __future__ import annotations

from datetime import date
from importlib.metadata import version
from pathlib import Path

from ledgerlib import Money, Transaction, monthly_summary, render_monthly_summary
from ledgerlib.formatting import format_money

ROOT = Path(__file__).resolve().parents[2]


def tx(day: date, amount: str) -> Transaction:
    return Transaction(f"T{day}{amount}", day, Money.of(amount, "EUR"))


def test_ledgerfmt_2_is_installed_and_pinned() -> None:
    assert version("ledgerfmt") == "2.0.0"
    requirements = (ROOT / "requirements.txt").read_text()
    assert "ledgerfmt==2.0.0" in requirements
    assert "ledgerfmt==1" not in requirements


def test_accounting_style_in_summary() -> None:
    rows = monthly_summary(
        [tx(date(2026, 3, 2), "1234.5"), tx(date(2026, 3, 3), "-34.5"), tx(date(2026, 4, 1), "-10")]
    )
    lines = render_monthly_summary(rows).splitlines()
    assert lines[2].split() == ["2026-03", "EUR", "2", "€1,234.50", "(€34.50)", "€1,200.00"]
    assert lines[3].split() == ["2026-04", "EUR", "1", "€0.00", "(€10.00)", "(€10.00)"]


def test_format_money_unchanged() -> None:
    assert format_money(Money.of("-1234.5", "EUR")) == "-€1,234.50"
    assert format_money(Money.of("1234.5", "JPY")) == "¥1,235"
    assert format_money(Money.of("1.2345", "BHD"), symbol=False) == "BHD 1.235"
    assert format_money(Money.of("-5", "USD"), symbol=False) == "-USD 5.00"
