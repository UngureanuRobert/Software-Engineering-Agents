from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ledgerlib import LedgerError, Money, ParseError, Transaction, read_transactions, write_transactions

STANDARD = """id,booked_on,amount,currency,description,counterparty,reference
T1,2026-03-02,250.00,EUR,Invoice payment,Acme GmbH,INV-0001
T2,2026-03-03,-19.99,EUR,Office supplies,Paper Co,
"""

BANK_A = """id;booked_on;amount;currency;description;counterparty;reference
T1;02.03.2026;250,00;EUR;Invoice payment;Acme GmbH;INV-0001
"""


def test_read_standard() -> None:
    first, second = read_transactions(STANDARD)
    assert first == Transaction(
        "T1", date(2026, 3, 2), Money.of("250.00", "EUR"), "Invoice payment", "Acme GmbH", "INV-0001"
    )
    assert second.amount.amount == Decimal("-19.99")
    assert second.reference == ""


def test_read_bank_a() -> None:
    (only,) = read_transactions(BANK_A, dialect="bank-a")
    assert only.booked_on == date(2026, 3, 2)
    assert only.amount == Money.of("250.00", "EUR")


def test_missing_columns() -> None:
    with pytest.raises(ParseError) as info:
        read_transactions("id,amount\nT1,1\n")
    assert info.value.line == 1


def test_bad_row_reports_line() -> None:
    text = STANDARD + "T3,2026-03-04,abc,EUR,x,y,\n"
    with pytest.raises(ParseError) as info:
        read_transactions(text)
    assert info.value.line == 4


def test_unknown_dialect() -> None:
    with pytest.raises(LedgerError):
        read_transactions(STANDARD, dialect="bank-z")


def test_round_trip_standard() -> None:
    transactions = read_transactions(STANDARD)
    assert read_transactions(write_transactions(transactions)) == transactions


def test_round_trip_bank_a() -> None:
    transactions = read_transactions(BANK_A, dialect="bank-a")
    text = write_transactions(transactions, dialect="bank-a")
    assert "250,00" in text
    assert read_transactions(text, dialect="bank-a") == transactions
