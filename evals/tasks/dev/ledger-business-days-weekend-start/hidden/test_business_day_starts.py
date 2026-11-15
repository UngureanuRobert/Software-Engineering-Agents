from __future__ import annotations

from datetime import date

import pytest

from ledgerlib import add_business_days


@pytest.mark.parametrize(
    ("start", "days", "expected"),
    [
        (date(2026, 3, 7), 1, date(2026, 3, 9)),  # Saturday
        (date(2026, 3, 8), 1, date(2026, 3, 9)),  # Sunday
        (date(2026, 3, 7), 5, date(2026, 3, 13)),
        (date(2026, 12, 25), 1, date(2026, 12, 28)),  # Christmas (Friday)
        (date(2025, 10, 3), 1, date(2025, 10, 6)),  # German Unity Day (Friday)
        (date(2026, 3, 8), -1, date(2026, 3, 6)),
        (date(2026, 3, 9), 1, date(2026, 3, 10)),
        (date(2026, 3, 6), 1, date(2026, 3, 9)),
        (date(2026, 3, 10), -2, date(2026, 3, 6)),
    ],
)
def test_start_is_never_counted(start: date, days: int, expected: date) -> None:
    assert add_business_days(start, days, "DE") == expected


def test_zero_still_rolls_forward() -> None:
    assert add_business_days(date(2026, 3, 7), 0, "DE") == date(2026, 3, 9)
