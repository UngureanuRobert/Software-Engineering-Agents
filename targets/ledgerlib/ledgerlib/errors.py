from __future__ import annotations


class LedgerError(Exception):
    """Base class for every error raised by ledgerlib."""


class UnknownCurrency(LedgerError):
    pass


class CurrencyMismatch(LedgerError):
    pass


class InvalidAmount(LedgerError):
    pass


class MissingRate(LedgerError):
    pass


class UnknownTaxRule(LedgerError):
    pass


class ParseError(LedgerError):
    def __init__(self, line: int, message: str) -> None:
        super().__init__(f"line {line}: {message}")
        self.line = line
        self.message = message
