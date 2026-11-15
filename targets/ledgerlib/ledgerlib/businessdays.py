"""Business-day arithmetic with fixed-date public holidays per region."""

from __future__ import annotations

from datetime import date, timedelta

COMMON_HOLIDAYS = ((1, 1), (5, 1), (12, 25), (12, 26))
REGIONAL_HOLIDAYS: dict[str, tuple[tuple[int, int], ...]] = {
    "DE": ((10, 3),),
    "FR": ((7, 14), (11, 11)),
    "RO": ((1, 24), (12, 1)),
    "GB": (),
    "NL": ((4, 27),),
}


def holidays(region: str, year: int) -> set[date]:
    days = COMMON_HOLIDAYS + REGIONAL_HOLIDAYS.get(region.upper(), ())
    return {date(year, month, day) for month, day in days}


def is_business_day(day: date, region: str) -> bool:
    return day.weekday() < 5 and day not in holidays(region, day.year)


def next_business_day(day: date, region: str) -> date:
    """``day`` itself if it is a business day, otherwise the first business day after it."""
    while not is_business_day(day, region):
        day += timedelta(days=1)
    return day


def add_business_days(start: date, days: int, region: str) -> date:
    """Move ``days`` business days from ``start``; ``start`` itself is never counted.

    ``add_business_days(friday, 1, ...)`` is the next Monday (if it is not a holiday). With ``days == 0`` the result
    is ``start`` rolled forward to a business day. Negative values move backwards.
    """
    if days == 0:
        return next_business_day(start, region)
    step = timedelta(days=1 if days > 0 else -1)
    remaining = abs(days)
    current = start
    while remaining:
        current += step
        if is_business_day(current, region):
            remaining -= 1
    return current


def business_days_between(start: date, end: date, region: str) -> int:
    """Business days in the half-open interval (start, end]; negative if end is before start."""
    if end < start:
        return -business_days_between(end, start, region)
    count = 0
    current = start
    while current < end:
        current += timedelta(days=1)
        if is_business_day(current, region):
            count += 1
    return count
