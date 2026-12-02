from __future__ import annotations

from datetime import date

import pytest

from ledgerlib import MissingRate, Money, RateTable, convert

DAY = date(2026, 5, 4)


def table() -> RateTable:
    rates = RateTable()
    rates.add_rate("EUR", "GBP", DAY, "0.8500")
    rates.add_rate("EUR", "JPY", date(2026, 5, 1), "160.00")  # three days old: still valid
    rates.add_rate("CHF", "EUR", DAY, "1.0400")  # published the other way round
    return rates


def test_gbp_to_jpy_goes_through_eur() -> None:
    # 100 GBP = 117.647... EUR = 18823.53 JPY
    assert convert(Money.of("100", "GBP"), "JPY", table(), DAY) == Money.of("18824", "JPY")


def test_legs_use_direct_and_inverse_rates() -> None:
    assert convert(Money.of("100", "CHF"), "GBP", table(), DAY) == Money.of("88.40", "GBP")
    assert convert(Money.of("100", "GBP"), "CHF", table(), DAY) == Money.of("113.12", "CHF")


def test_rounding_happens_once() -> None:
    # 1 GBP = 1.176470... EUR = 188.24 JPY; rounding the EUR leg first (1.18 EUR) would give 189 JPY
    assert convert(Money.of("1", "GBP"), "JPY", table(), DAY) == Money.of("188", "JPY")
    # 0.29 GBP = 0.341176... EUR = 54.588 JPY -> 55; via 0.34 EUR it would be 54
    assert convert(Money.of("0.29", "GBP"), "JPY", table(), DAY) == Money.of("55", "JPY")


def test_a_rate_of_the_pair_itself_wins() -> None:
    rates = table()
    rates.add_rate("GBP", "JPY", DAY, "190.00")
    assert convert(Money.of("100", "GBP"), "JPY", rates, DAY) == Money.of("19000", "JPY")
    rates = table()
    rates.add_rate("JPY", "GBP", DAY, "0.005")  # inverse of the pair: 1 GBP = 200 JPY
    assert convert(Money.of("100", "GBP"), "JPY", rates, DAY) == Money.of("20000", "JPY")


def test_a_missing_or_stale_leg_raises() -> None:
    with pytest.raises(MissingRate):
        convert(Money.of("100", "USD"), "JPY", table(), DAY)  # no USD leg
    with pytest.raises(MissingRate):
        convert(Money.of("100", "GBP"), "JPY", table(), date(2026, 5, 9))  # the JPY leg is 8 days old


def test_another_pivot() -> None:
    rates = RateTable(pivot="USD")
    rates.add_rate("USD", "EUR", DAY, "0.92")
    rates.add_rate("USD", "CHF", DAY, "0.88")
    # 100 EUR = 108.695... USD = 95.65 CHF
    assert convert(Money.of("100", "EUR"), "CHF", rates, DAY) == Money.of("95.65", "CHF")
    with pytest.raises(MissingRate):
        table_without_usd = RateTable(pivot="USD")
        table_without_usd.add_rate("EUR", "GBP", DAY, "0.85")
        table_without_usd.add_rate("EUR", "JPY", DAY, "160")
        convert(Money.of("1", "GBP"), "JPY", table_without_usd, DAY)


def test_pairs_with_the_pivot_are_unchanged() -> None:
    assert convert(Money.of("100", "EUR"), "GBP", table(), DAY) == Money.of("85.00", "GBP")
    assert convert(Money.of("100", "EUR"), "CHF", table(), DAY) == Money.of("96.15", "CHF")
