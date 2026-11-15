"""ledgerfmt 2.0 — plain-text formatting for amounts and tables.

Breaking changes from 1.x:

- ``money(amount, currency, symbol=True, decimals=2)`` is now
  ``format_amount(amount, currency, *, style="symbol", decimals=2)`` with ``style`` one of
  ``"symbol"`` (``-€1,234.50``), ``"code"`` (``-EUR 1,234.50``) or ``"accounting"`` (``(€1,234.50)``).
- ``table(rows, headers, align=None)`` is now ``render_table(rows, *, headers, align=None, border=False)``.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal

__version__ = "2.0.0"

SYMBOLS = {"EUR": "€", "USD": "$", "GBP": "£", "JPY": "¥", "CHF": "CHF ", "RON": "lei ", "BHD": "BD "}
STYLES = ("symbol", "code", "accounting")


def format_amount(amount: Decimal, currency: str, *, style: str = "symbol", decimals: int = 2) -> str:
    if style not in STYLES:
        raise ValueError(f"unknown style {style!r}; use one of {', '.join(STYLES)}")
    amount = Decimal(amount)
    quantum = Decimal(1).scaleb(-decimals)
    body = f"{abs(amount).quantize(quantum, rounding=ROUND_HALF_UP):,.{decimals}f}"
    prefix = currency + " " if style == "code" else SYMBOLS.get(currency, currency + " ")
    negative = amount < 0
    if style == "accounting":
        return f"({prefix}{body})" if negative else f"{prefix}{body}"
    return f"{'-' if negative else ''}{prefix}{body}"


def render_table(
    rows: Sequence[Sequence[object]],
    *,
    headers: Sequence[str],
    align: Sequence[str] | None = None,
    border: bool = False,
) -> str:
    cells = [[str(h) for h in headers]] + [[str(c) for c in row] for row in rows]
    columns = len(headers)
    if any(len(row) != columns for row in cells):
        raise ValueError("every row needs one cell per header")
    align = list(align) if align is not None else ["l"] * columns
    widths = [max(len(row[i]) for row in cells) for i in range(columns)]

    def line(row: list[str]) -> str:
        parts = [c.rjust(w) if a == "r" else c.ljust(w) for c, w, a in zip(row, widths, align, strict=True)]
        text = "  ".join(parts)
        return f"| {text} |" if border else text.rstrip()

    rule = "  ".join("-" * w for w in widths)
    if border:
        rule = f"| {rule} |"
    return "\n".join([line(cells[0]), rule, *(line(row) for row in cells[1:])])
