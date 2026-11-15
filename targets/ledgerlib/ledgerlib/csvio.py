"""CSV import and export of bank transactions.

Two dialects exist: ``standard`` (comma separated, ISO dates, ``.`` decimals) and ``bank-a`` (the export format of
our main bank: ``;`` separated, ``dd.mm.yyyy`` dates, ``,`` decimals).
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from ledgerlib.errors import LedgerError, ParseError
from ledgerlib.money import Money
from ledgerlib.transactions import Transaction

COLUMNS = ("id", "booked_on", "amount", "currency", "description", "counterparty", "reference")

DIALECTS: dict[str, dict[str, str]] = {
    "standard": {"delimiter": ",", "date_format": "%Y-%m-%d", "decimal": "."},
    "bank-a": {"delimiter": ";", "date_format": "%d.%m.%Y", "decimal": ","},
}


def _dialect(name: str) -> dict[str, str]:
    try:
        return DIALECTS[name]
    except KeyError as exc:
        raise LedgerError(f"unknown CSV dialect {name!r}") from exc


def parse_amount(text: str, decimal_separator: str = ".") -> Decimal:
    cleaned = text.strip()
    if decimal_separator != ".":
        cleaned = cleaned.replace(decimal_separator, ".")
    try:
        return Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"not an amount: {text!r}") from exc


def format_amount(value: Decimal, decimal_separator: str = ".") -> str:
    text = format(value, "f")
    return text.replace(".", decimal_separator) if decimal_separator != "." else text


def parse_date(text: str, date_format: str) -> date:
    return datetime.strptime(text.strip(), date_format).date()


def read_transactions(text: str, *, dialect: str = "standard") -> list[Transaction]:
    options = _dialect(dialect)
    reader = csv.DictReader(io.StringIO(text), delimiter=options["delimiter"])
    missing = [c for c in COLUMNS if c not in (reader.fieldnames or [])]
    if missing:
        raise ParseError(1, f"missing columns: {', '.join(missing)}")
    transactions: list[Transaction] = []
    for row in reader:
        line = reader.line_num
        try:
            amount = parse_amount(row["amount"], options["decimal"])
            transactions.append(
                Transaction(
                    id=row["id"].strip(),
                    booked_on=parse_date(row["booked_on"], options["date_format"]),
                    amount=Money(amount, row["currency"].strip()),
                    description=row["description"],
                    counterparty=row["counterparty"],
                    reference=row["reference"].strip(),
                )
            )
        except (ValueError, LedgerError) as exc:
            raise ParseError(line, str(exc)) from exc
    return transactions


def write_transactions(transactions: Iterable[Transaction], *, dialect: str = "standard") -> str:
    options = _dialect(dialect)
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=options["delimiter"], lineterminator="\n")
    writer.writerow(COLUMNS)
    for t in transactions:
        writer.writerow(
            [
                t.id,
                t.booked_on.strftime(options["date_format"]),
                format_amount(t.amount.amount, options["decimal"]),
                t.amount.currency,
                t.description,
                t.counterparty,
                t.reference,
            ]
        )
    return buffer.getvalue()
