"""Foreign exchange: dated rate tables and conversion.

A rate ``(base, quote, day) = r`` means ``1 base = r quote`` on that day. Conversion rounds once, to the target
currency's minor unit, with banker's rounding (ROUND_HALF_EVEN) as the treasury department requires.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal

from ledgerlib.currency import get_currency
from ledgerlib.errors import InvalidAmount, MissingRate
from ledgerlib.money import Money, to_decimal

MAX_RATE_AGE_DAYS = 7


class RateTable:
    def __init__(self) -> None:
        self._rates: dict[tuple[str, str], dict[date, Decimal]] = {}

    def add_rate(self, base: str, quote: str, day: date, rate: Decimal | int | str) -> None:
        value = to_decimal(rate)
        if value <= 0:
            raise InvalidAmount("an exchange rate must be positive")
        pair = (get_currency(base).code, get_currency(quote).code)
        self._rates.setdefault(pair, {})[day] = value

    def _lookup(self, base: str, quote: str, day: date) -> Decimal | None:
        by_day = self._rates.get((base, quote))
        if not by_day:
            return None
        for age in range(MAX_RATE_AGE_DAYS + 1):
            rate = by_day.get(day - timedelta(days=age))
            if rate is not None:
                return rate
        return None

    def rate(self, base: str, quote: str, day: date) -> Decimal:
        """The rate on ``day``, or the latest one published at most MAX_RATE_AGE_DAYS before it."""
        base, quote = get_currency(base).code, get_currency(quote).code
        if base == quote:
            return Decimal(1)
        direct = self._lookup(base, quote, day)
        if direct is not None:
            return direct
        inverse = self._lookup(quote, base, day)
        if inverse is not None:
            return Decimal(1) / inverse
        raise MissingRate(f"no {base}/{quote} rate on or up to {MAX_RATE_AGE_DAYS} days before {day}")


def convert(money: Money, to: str, table: RateTable, day: date) -> Money:
    """Convert ``money`` into currency ``to`` using the rate valid on ``day``."""
    target = get_currency(to)
    if target.code == money.currency:
        return money
    rate = table.rate(money.currency, target.code, day)
    amount = (money.amount * rate).quantize(target.quantum, rounding=ROUND_HALF_EVEN)
    return Money(amount, target.code)
