from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ledgerlib.errors import UnknownCurrency


@dataclass(frozen=True)
class Currency:
    code: str
    exponent: int
    name: str

    @property
    def quantum(self) -> Decimal:
        """The smallest unit, e.g. Decimal("0.01") for EUR and Decimal("1") for JPY."""
        return Decimal(1).scaleb(-self.exponent)


CURRENCIES: dict[str, Currency] = {
    c.code: c
    for c in (
        Currency("EUR", 2, "Euro"),
        Currency("USD", 2, "US Dollar"),
        Currency("GBP", 2, "Pound Sterling"),
        Currency("CHF", 2, "Swiss Franc"),
        Currency("RON", 2, "Romanian Leu"),
        Currency("JPY", 0, "Yen"),
        Currency("BHD", 3, "Bahraini Dinar"),
    )
}


def get_currency(code: str) -> Currency:
    try:
        return CURRENCIES[code.upper()]
    except KeyError as exc:
        raise UnknownCurrency(f"unknown currency {code!r}") from exc
