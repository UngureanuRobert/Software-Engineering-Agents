"""ledgerfmt 1.4 — plain-text formatting for amounts and tables."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal

__version__ = "1.4.0"

SYMBOLS = {"EUR": "€", "USD": "$", "GBP": "£", "JPY": "¥", "CHF": "CHF ", "RON": "lei ", "BHD": "BD "}


def _grouped(amount: Decimal, decimals: int) -> str:
    quantum = Decimal(1).scaleb(-decimals)
    text = f"{abs(amount).quantize(quantum, rounding=ROUND_HALF_UP):,.{decimals}f}"
    return text


def money(amount: Decimal, currency: str, symbol: bool = True, decimals: int = 2) -> str:
    """Format an amount: ``money(Decimal("-1234.5"), "EUR")`` -> ``"-€1,234.50"``."""
    body = _grouped(Decimal(amount), decimals)
    prefix = SYMBOLS.get(currency, currency + " ") if symbol else currency + " "
    sign = "-" if Decimal(amount) < 0 else ""
    return f"{sign}{prefix}{body}"


def table(rows: Sequence[Sequence[object]], headers: Sequence[str], align: Sequence[str] | None = None) -> str:
    """Render rows as a fixed-width table. ``align`` holds "l" or "r" per column (default: left)."""
    cells = [[str(h) for h in headers]] + [[str(c) for c in row] for row in rows]
    columns = len(headers)
    if any(len(row) != columns for row in cells):
        raise ValueError("every row needs one cell per header")
    align = list(align) if align is not None else ["l"] * columns
    widths = [max(len(row[i]) for row in cells) for i in range(columns)]

    def line(row: list[str]) -> str:
        parts = [c.rjust(w) if a == "r" else c.ljust(w) for c, w, a in zip(row, widths, align, strict=True)]
        return "  ".join(parts).rstrip()

    rule = "  ".join("-" * w for w in widths)
    return "\n".join([line(cells[0]), rule, *(line(row) for row in cells[1:])])
