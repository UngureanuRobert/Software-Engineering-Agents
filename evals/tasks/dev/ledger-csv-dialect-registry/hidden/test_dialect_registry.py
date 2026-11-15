from __future__ import annotations

import dataclasses
import uuid
from datetime import date

import pytest

from ledgerlib import LedgerError, Money, Transaction, read_transactions, write_transactions
from ledgerlib.dialects import Dialect, get_dialect, register_dialect

SAMPLE = [
    Transaction("T1", date(2026, 3, 2), Money.of("1250.50", "EUR"), "Rent, March", "Landlord", "R-1"),
    Transaction("T2", date(2026, 3, 3), Money.of("-9.99", "EUR"), "Coffee", "Cafe", ""),
]


def test_builtin_dialects() -> None:
    assert get_dialect("standard") == Dialect(name="standard", delimiter=",", date_format="%Y-%m-%d", decimal=".")
    assert get_dialect("bank-a") == Dialect(name="bank-a", delimiter=";", date_format="%d.%m.%Y", decimal=",")


def test_dialect_is_frozen() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        get_dialect("standard").delimiter = "|"  # type: ignore[misc]


def test_register_and_use_by_name_and_instance() -> None:
    name = f"bank-{uuid.uuid4().hex[:8]}"
    dialect = Dialect(name=name, delimiter="|", date_format="%Y/%m/%d", decimal=",")
    register_dialect(dialect)
    assert get_dialect(name) is dialect
    by_name = write_transactions(SAMPLE, dialect=name)
    assert by_name.splitlines()[1] == "T1|2026/03/02|1250,50|EUR|Rent, March|Landlord|R-1"
    assert read_transactions(by_name, dialect=name) == SAMPLE
    assert write_transactions(SAMPLE, dialect=dialect) == by_name
    assert read_transactions(by_name, dialect=dialect) == SAMPLE


def test_unregistered_instance_works_too() -> None:
    dialect = Dialect(name=f"adhoc-{uuid.uuid4().hex[:8]}", delimiter="\t", date_format="%d/%m/%Y", decimal=".")
    assert read_transactions(write_transactions(SAMPLE, dialect=dialect), dialect=dialect) == SAMPLE


def test_duplicate_registration_is_rejected() -> None:
    with pytest.raises(ValueError):
        register_dialect(Dialect(name="standard", delimiter=",", date_format="%Y-%m-%d", decimal="."))


def test_unknown_dialect() -> None:
    with pytest.raises(LedgerError):
        get_dialect("bank-zzz")
    with pytest.raises(LedgerError):
        read_transactions("id\n", dialect="bank-zzz")


def test_existing_calls_unchanged() -> None:
    text = write_transactions(SAMPLE)
    assert text.splitlines()[0] == "id,booked_on,amount,currency,description,counterparty,reference"
    assert read_transactions(text) == SAMPLE
    bank_a = write_transactions(SAMPLE, dialect="bank-a")
    assert bank_a.splitlines()[1] == "T1;02.03.2026;1250,50;EUR;Rent, March;Landlord;R-1"
