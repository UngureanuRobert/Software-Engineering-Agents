from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ledgerlib import Money, RateTable, convert

DAY = date(2026, 3, 10)


@pytest.fixture
def table() -> RateTable:
    rates = RateTable()
    rates.add_rate("EUR", "USD", DAY, "1.0000")
    rates.add_rate("EUR", "GBP", DAY, "0.8550")
    rates.add_rate("EUR", "JPY", DAY, "1")
    rates.add_rate("EUR", "BHD", DAY, "0.4100")
    return rates


@pytest.mark.parametrize(
    ("amount", "expected"),
    [("2.675", "2.68"), ("1.115", "1.12"), ("10.075", "10.08"), ("0.125", "0.12"), ("8.345", "8.34"), ("2.665", "2.66")],
)
def test_half_even_on_exact_values(table: RateTable, amount: str, expected: str) -> None:
    assert convert(Money.of(amount, "EUR"), "USD", table, DAY) == Money.of(expected, "USD")


def test_result_is_quantized_to_minor_unit(table: RateTable) -> None:
    result = convert(Money.of("108.5", "EUR"), "USD", table, DAY)
    assert result.amount.as_tuple().exponent == -2
    assert str(result.amount) == "108.50"


@pytest.mark.parametrize(("amount", "expected"), [("2.5", "2"), ("3.5", "4"), ("1234.49", "1234")])
def test_zero_decimal_currency(table: RateTable, amount: str, expected: str) -> None:
    result = convert(Money.of(amount, "EUR"), "JPY", table, DAY)
    assert result == Money.of(expected, "JPY")
    assert result.amount.as_tuple().exponent == 0


def test_three_decimal_currency(table: RateTable) -> None:
    result = convert(Money.of("12.345", "EUR"), "BHD", table, DAY)
    assert result.amount == Decimal("5.061")
    assert result.amount.as_tuple().exponent == -3


def test_large_amounts_stay_exact(table: RateTable) -> None:
    result = convert(Money.of("123456789012345.675", "EUR"), "USD", table, DAY)
    assert result.amount == Decimal("123456789012345.68")


def test_inverse_rate_conversion(table: RateTable) -> None:
    # 100 GBP at 1/0.8550 EUR per GBP = 116.959064... EUR
    assert convert(Money.of("100", "GBP"), "EUR", table, DAY) == Money.of("116.96", "EUR")
