"""Accounts-receivable aging and monthly cash summaries."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from ledgerlib.formatting import format_money, render_table
from ledgerlib.invoice import Invoice
from ledgerlib.money import Money
from ledgerlib.transactions import Transaction

AGING_BUCKETS = ("current", "1-30", "31-60", "61-90", "90+")


@dataclass(frozen=True)
class AgingRow:
    currency: str
    bucket: str
    invoices: int
    amount: Money


def aging_bucket(days_overdue: int) -> str:
    if days_overdue <= 0:
        return "current"
    if days_overdue <= 30:
        return "1-30"
    if days_overdue <= 60:
        return "31-60"
    if days_overdue <= 90:
        return "61-90"
    return "90+"


def aging_report(invoices: Iterable[Invoice], as_of: date) -> list[AgingRow]:
    """Outstanding balances of open invoices grouped by currency and by days past due."""
    totals: dict[tuple[str, str], tuple[int, Money]] = {}
    for inv in invoices:
        if inv.status != "open":
            continue
        balance = inv.balance()
        if balance.amount <= 0:
            continue
        key = (inv.currency, aging_bucket(inv.days_overdue(as_of)))
        count, amount = totals.get(key, (0, Money.zero(inv.currency)))
        totals[key] = (count + 1, amount + balance)
    rows = [
        AgingRow(currency=currency, bucket=bucket, invoices=count, amount=amount)
        for (currency, bucket), (count, amount) in totals.items()
    ]
    rows.sort(key=lambda r: (r.currency, AGING_BUCKETS.index(r.bucket)))
    return rows


@dataclass(frozen=True)
class MonthRow:
    month: str
    currency: str
    transactions: int
    inflow: Money
    outflow: Money

    @property
    def net(self) -> Money:
        return self.inflow + self.outflow


def monthly_summary(transactions: Iterable[Transaction]) -> list[MonthRow]:
    """Per month and currency: count, money in (positive) and money out (negative)."""
    groups: dict[tuple[str, str], list[Transaction]] = defaultdict(list)
    for t in transactions:
        groups[(t.booked_on.strftime("%Y-%m"), t.amount.currency)].append(t)
    rows = []
    for (month, currency), items in sorted(groups.items()):
        inflow = Money.zero(currency)
        outflow = Money.zero(currency)
        for t in items:
            if t.amount.amount >= 0:
                inflow = inflow + t.amount
            else:
                outflow = outflow + t.amount
        rows.append(MonthRow(month=month, currency=currency, transactions=len(items), inflow=inflow, outflow=outflow))
    return rows


def render_monthly_summary(rows: Iterable[MonthRow]) -> str:
    table_rows = [
        [r.month, r.currency, r.transactions, format_money(r.inflow), format_money(r.outflow), format_money(r.net)]
        for r in rows
    ]
    return render_table(
        table_rows,
        headers=["Month", "Currency", "Count", "In", "Out", "Net"],
        align=["l", "l", "r", "r", "r", "r"],
    )
