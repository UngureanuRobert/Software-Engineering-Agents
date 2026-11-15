from __future__ import annotations

from decimal import Decimal

import pytest

from ledgerlib import InvalidAmount, Money, sum_money


def amounts(parts: list[Money]) -> list[str]:
    return [str(p.amount) for p in parts]


@pytest.mark.parametrize(
    ("amount", "currency", "ratios", "expected"),
    [
        ("100.00", "EUR", [1, 1, 1], ["33.34", "33.33", "33.33"]),
        ("0.05", "EUR", [70, 20, 10], ["0.04", "0.01", "0.00"]),
        ("100", "JPY", [1, 2], ["33", "67"]),
        ("10.000", "BHD", [1, 1, 1], ["3.334", "3.333", "3.333"]),
        ("-100.00", "EUR", [1, 1, 1], ["-33.34", "-33.33", "-33.33"]),
        ("10.00", "EUR", [1, 0, 1], ["5.00", "0.00", "5.00"]),
        ("1.00", "EUR", [Decimal("0.5"), Decimal("0.25"), Decimal("0.25")], ["0.50", "0.25", "0.25"]),
        ("0.01", "EUR", [1, 1], ["0.01", "0.00"]),
        ("0.02", "EUR", [1, 3, 3], ["0.00", "0.01", "0.01"]),
    ],
)
def test_allocate(amount: str, currency: str, ratios, expected: list[str]) -> None:
    money = Money.of(amount, currency)
    parts = money.allocate(ratios)
    assert [Decimal(a) for a in amounts(parts)] == [Decimal(e) for e in expected]
    assert all(p.currency == money.currency for p in parts)
    assert sum_money(parts, currency) == money


@pytest.mark.parametrize("seed", range(20))
def test_parts_always_sum_up(seed: int) -> None:
    import random

    rng = random.Random(seed)
    money = Money.of(Decimal(rng.randint(-100_000, 100_000)) / 100, "EUR")
    ratios = [rng.randint(0, 9) for _ in range(rng.randint(1, 7))] + [1]
    parts = money.allocate(ratios)
    assert sum_money(parts, "EUR") == money
    assert all(p.amount == p.amount.quantize(Decimal("0.01")) for p in parts)


@pytest.mark.parametrize("ratios", [[], [0, 0], [1, -1], [-1]])
def test_invalid_ratios(ratios) -> None:
    with pytest.raises(ValueError):
        Money.of("10", "EUR").allocate(ratios)


def test_amount_must_be_whole_minor_units() -> None:
    with pytest.raises(InvalidAmount):
        Money.of("10.005", "EUR").allocate([1, 1])
