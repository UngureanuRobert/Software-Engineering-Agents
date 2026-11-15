from __future__ import annotations

from decimal import Decimal

import pytest

from ledgerlib import CurrencyMismatch, InvalidAmount, Money, UnknownCurrency, get_currency, sum_money


def test_money_from_str_and_int() -> None:
    assert Money.of("12.50", "eur") == Money(Decimal("12.50"), "EUR")
    assert Money.of(3, "USD").amount == Decimal(3)


@pytest.mark.parametrize("bad", [1.5, True, "abc", "NaN", "Infinity"])
def test_rejects_bad_amounts(bad) -> None:
    with pytest.raises(InvalidAmount):
        Money.of(bad, "EUR")


def test_unknown_currency() -> None:
    with pytest.raises(UnknownCurrency):
        Money.of("1", "XYZ")


def test_arithmetic() -> None:
    a = Money.of("10.10", "EUR")
    b = Money.of("0.20", "EUR")
    assert a + b == Money.of("10.30", "EUR")
    assert a - b == Money.of("9.90", "EUR")
    assert -a == Money.of("-10.10", "EUR")
    assert a * 3 == Money.of("30.30", "EUR")
    assert 2 * b == Money.of("0.40", "EUR")


def test_multiplying_by_float_is_rejected() -> None:
    with pytest.raises(InvalidAmount):
        Money.of("1", "EUR") * 1.1  # type: ignore[operator]


def test_currency_mismatch() -> None:
    with pytest.raises(CurrencyMismatch):
        Money.of("1", "EUR") + Money.of("1", "USD")


def test_ordering() -> None:
    assert Money.of("1", "EUR") < Money.of("2", "EUR")
    assert max(Money.of("5", "EUR"), Money.of("3", "EUR")) == Money.of("5", "EUR")
    with pytest.raises(CurrencyMismatch):
        _ = Money.of("1", "EUR") < Money.of("2", "USD")


@pytest.mark.parametrize(
    ("amount", "currency", "expected"),
    [("1.005", "EUR", "1.01"), ("2.5", "JPY", "3"), ("0.0005", "BHD", "0.001"), ("-1.005", "EUR", "-1.01")],
)
def test_rounded_uses_currency_exponent(amount: str, currency: str, expected: str) -> None:
    assert Money.of(amount, currency).rounded().amount == Decimal(expected)


def test_str() -> None:
    assert str(Money.of("1234.5", "EUR")) == "1234.50 EUR"
    assert str(Money.of("1234.5", "JPY")) == "1235 JPY"


def test_sum_money() -> None:
    assert sum_money([Money.of("1.1", "EUR"), Money.of("2.2", "EUR")], "EUR") == Money.of("3.3", "EUR")
    assert sum_money([], "USD") == Money.zero("USD")


def test_currency_quantum() -> None:
    assert get_currency("jpy").quantum == Decimal(1)
    assert get_currency("BHD").quantum == Decimal("0.001")


def test_money_is_hashable() -> None:
    assert len({Money.of("1.0", "EUR"), Money.of("1.00", "EUR"), Money.of("1", "USD")}) == 2
