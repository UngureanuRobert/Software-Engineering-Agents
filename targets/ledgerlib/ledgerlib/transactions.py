from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from ledgerlib.money import Money


@dataclass(frozen=True)
class Transaction:
    """A booked bank transaction. Positive amounts are money received."""

    id: str
    booked_on: date
    amount: Money
    description: str = ""
    counterparty: str = ""
    reference: str = ""

    @property
    def is_inflow(self) -> bool:
        return self.amount.amount > 0
