from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ledgerlib import Customer, Invoice, LineItem, Money


@pytest.fixture
def customer() -> Customer:
    return Customer(id="C-1", name="Acme GmbH", region="DE")


@pytest.fixture
def make_invoice(customer: Customer):
    counter = iter(range(1, 10_000))

    def _make(*amounts: str, currency: str = "EUR", **fields) -> Invoice:
        number = fields.pop("number", f"INV-{next(counter):04d}")
        lines = [
            LineItem(f"item {i}", Decimal(1), Money.of(a, currency), tax_code=fields.pop("tax_code", "zero"))
            for i, a in enumerate(amounts or ("100",))
        ]
        return Invoice(
            number=number,
            customer=fields.pop("customer", customer),
            issue_date=fields.pop("issue_date", date(2026, 3, 1)),
            due_date=fields.pop("due_date", date(2026, 3, 31)),
            currency=currency,
            lines=lines,
            **fields,
        )

    return _make
