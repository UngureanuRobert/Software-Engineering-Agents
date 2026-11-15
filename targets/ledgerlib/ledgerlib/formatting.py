"""Presentation helpers on top of the ledgerfmt package."""

from __future__ import annotations

from collections.abc import Sequence

import ledgerfmt

from ledgerlib.money import Money


def format_money(money: Money, *, symbol: bool = True) -> str:
    """``format_money(Money.of("-1234.5", "EUR"))`` -> ``"-€1,234.50"``."""
    return ledgerfmt.money(money.amount, money.currency, symbol=symbol, decimals=money.exponent)


def render_table(rows: Sequence[Sequence[object]], headers: Sequence[str], align: Sequence[str] | None = None) -> str:
    return ledgerfmt.table(rows, headers, align)
