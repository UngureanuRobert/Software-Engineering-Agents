from __future__ import annotations

from datetime import date

import pytest

from ledgerlib import add_business_days, business_days_between, is_business_day, next_business_day

FRIDAY = date(2026, 3, 6)
MONDAY = date(2026, 3, 9)


def test_weekend_is_not_a_business_day() -> None:
    assert is_business_day(FRIDAY, "DE")
    assert not is_business_day(date(2026, 3, 7), "DE")
    assert not is_business_day(date(2026, 3, 8), "DE")


def test_regional_holidays() -> None:
    unity_day = date(2026, 10, 2)  # a Friday, but 3 October is Saturday in 2026 -> use 2025
    assert is_business_day(unity_day, "DE")
    assert not is_business_day(date(2025, 10, 3), "DE")
    assert is_business_day(date(2025, 10, 3), "FR")
    assert not is_business_day(date(2026, 12, 1), "RO")


def test_next_business_day() -> None:
    assert next_business_day(FRIDAY, "DE") == FRIDAY
    assert next_business_day(date(2026, 3, 7), "DE") == MONDAY


@pytest.mark.parametrize(
    ("start", "days", "expected"),
    [
        (MONDAY, 1, date(2026, 3, 10)),
        (MONDAY, 5, date(2026, 3, 16)),
        (MONDAY, -1, FRIDAY),
        (date(2026, 12, 23), 2, date(2026, 12, 28)),  # skips Christmas (Fri) and the weekend
    ],
)
def test_add_business_days(start: date, days: int, expected: date) -> None:
    assert add_business_days(start, days, "DE") == expected


def test_add_zero_business_days_rolls_forward() -> None:
    assert add_business_days(date(2026, 3, 7), 0, "DE") == MONDAY


def test_business_days_between() -> None:
    assert business_days_between(MONDAY, date(2026, 3, 13), "DE") == 4
    assert business_days_between(date(2026, 3, 13), MONDAY, "DE") == -4
    assert business_days_between(FRIDAY, MONDAY, "DE") == 1
    assert business_days_between(MONDAY, MONDAY, "DE") == 0
