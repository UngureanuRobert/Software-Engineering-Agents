from __future__ import annotations

from decimal import Decimal

import pytest

from ledgerlib import ParseError, read_transactions

STANDARD_HEADER = "id,booked_on,amount,currency,description,counterparty,reference\n"
BANK_A_HEADER = "id;booked_on;amount;currency;description;counterparty;reference\n"


def standard(amount: str) -> str:
    return STANDARD_HEADER + f'T1,2026-03-02,"{amount}",EUR,x,y,\n'


def bank_a(amount: str) -> str:
    return BANK_A_HEADER + f"T1;02.03.2026;{amount};EUR;x;y;\n"


@pytest.mark.parametrize(
    ("amount", "expected"),
    [("1,234.56", "1234.56"), ("-12,345.00", "-12345.00"), ("1,234,567.8", "1234567.8"), ("999.99", "999.99"), ("12", "12")],
)
def test_standard_grouping(amount: str, expected: str) -> None:
    (t,) = read_transactions(standard(amount))
    assert t.amount.amount == Decimal(expected)


@pytest.mark.parametrize(
    ("amount", "expected"),
    [("1.234,56", "1234.56"), ("-12.345,00", "-12345.00"), ("1.234.567,8", "1234567.8"), ("250,00", "250.00"), ("7", "7")],
)
def test_bank_a_grouping(amount: str, expected: str) -> None:
    (t,) = read_transactions(bank_a(amount), dialect="bank-a")
    assert t.amount.amount == Decimal(expected)


@pytest.mark.parametrize("amount", ["1,23,4.5", "12.34.56", "1,2345.00", ",123.00", "1,234.5.6"])
def test_standard_malformed(amount: str) -> None:
    with pytest.raises(ParseError) as info:
        read_transactions(standard(amount))
    assert info.value.line == 2


@pytest.mark.parametrize("amount", ["1.23,4", "12,34,56", "1.2345,00"])
def test_bank_a_malformed(amount: str) -> None:
    with pytest.raises(ParseError) as info:
        read_transactions(bank_a(amount), dialect="bank-a")
    assert info.value.line == 2
