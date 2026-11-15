from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ledgerlib import InvalidAmount, MissingRate, Money, RateTable, convert

DAY = date(2026, 3, 10)


@pytest.fixture
def table() -> RateTable:
    rates = RateTable()
    rates.add_rate("EUR", "USD", DAY, "1.0850")
    rates.add_rate("EUR", "JPY", DAY, "162.40")
    rates.add_rate("GBP", "EUR", date(2026, 3, 6), "1.1700")
    return rates


def test_direct_rate(table: RateTable) -> None:
    assert table.rate("EUR", "USD", DAY) == Decimal("1.0850")


def test_same_currency_rate_is_one(table: RateTable) -> None:
    assert table.rate("EUR", "eur", DAY) == 1


def test_inverse_rate(table: RateTable) -> None:
    assert table.rate("USD", "EUR", DAY) == Decimal(1) / Decimal("1.0850")


def test_falls_back_to_recent_rate(table: RateTable) -> None:
    assert table.rate("GBP", "EUR", DAY) == Decimal("1.1700")


def test_stale_rate_is_missing(table: RateTable) -> None:
    with pytest.raises(MissingRate):
        table.rate("GBP", "EUR", date(2026, 3, 20))


def test_rate_before_publication_is_missing(table: RateTable) -> None:
    with pytest.raises(MissingRate):
        table.rate("EUR", "USD", date(2026, 3, 9))


def test_rates_must_be_positive() -> None:
    with pytest.raises(InvalidAmount):
        RateTable().add_rate("EUR", "USD", DAY, "0")


def test_convert(table: RateTable) -> None:
    assert convert(Money.of("100", "EUR"), "USD", table, DAY) == Money.of("108.50", "USD")


def test_convert_to_zero_decimal_currency(table: RateTable) -> None:
    assert convert(Money.of("10.00", "EUR"), "JPY", table, DAY) == Money.of("1624", "JPY")


def test_convert_same_currency_is_identity(table: RateTable) -> None:
    money = Money.of("10.123", "EUR")
    assert convert(money, "EUR", table, DAY) is money
