from __future__ import annotations

from datetime import date

import pytest

from ledgerlib import Money, Transaction, read_transactions, write_transactions

TEXTS = [
    "Rent, March",
    'Invoice "INV-7" (part 1)',
    "line one\nline two",
    "semi;colon",
    "mixed, \"quotes\"; and\nbreaks",
    "plain",
]


@pytest.mark.parametrize("dialect", ["standard", "bank-a"])
@pytest.mark.parametrize("text", TEXTS)
def test_round_trip(dialect: str, text: str) -> None:
    original = [
        Transaction("T1", date(2026, 3, 2), Money.of("-1250.50", "EUR"), text, f"Counter, {text}", "REF;1"),
        Transaction("T2", date(2026, 3, 3), Money.of("10", "EUR"), "ok", "Acme", ""),
    ]
    assert read_transactions(write_transactions(original, dialect=dialect), dialect=dialect) == original


def test_header_unchanged() -> None:
    text = write_transactions([], dialect="standard")
    assert text.splitlines()[0] == "id,booked_on,amount,currency,description,counterparty,reference"
    assert write_transactions([], dialect="bank-a").splitlines()[0].split(";")[0] == "id"
