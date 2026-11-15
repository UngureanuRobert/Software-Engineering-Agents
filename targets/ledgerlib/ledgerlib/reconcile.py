"""Match incoming bank transactions to open invoices.

Two passes, in this order:

1. **Reference**: the transaction reference equals the invoice number (case-insensitive, surrounding spaces ignored)
   and the amount equals the invoice balance.
2. **Amount**: same currency and amount as the invoice balance, booked between the issue date and ``window_days``
   after the due date. When several invoices qualify, the one issued first wins (then the lowest number).

Each invoice and each transaction is matched at most once. Transactions are considered in their input order.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta

from ledgerlib.invoice import Invoice
from ledgerlib.transactions import Transaction


@dataclass(frozen=True)
class Match:
    transaction_id: str
    invoice_number: str
    method: str


@dataclass
class ReconciliationResult:
    matches: list[Match] = field(default_factory=list)
    unmatched_transactions: list[str] = field(default_factory=list)
    unmatched_invoices: list[str] = field(default_factory=list)


def _key(reference: str) -> str:
    return reference.strip().upper()


def reconcile(
    transactions: Sequence[Transaction], invoices: Sequence[Invoice], *, window_days: int = 10
) -> ReconciliationResult:
    open_invoices = [inv for inv in invoices if inv.status == "open"]
    balances = {inv.number: inv.balance() for inv in open_invoices}
    matched_invoices: set[str] = set()
    matched_transactions: set[str] = set()
    result = ReconciliationResult()
    incoming = [t for t in transactions if t.is_inflow]

    for t in incoming:
        if not t.reference:
            continue
        for inv in open_invoices:
            if inv.number in matched_invoices:
                continue
            if _key(inv.number) == _key(t.reference) and balances[inv.number] == t.amount:
                result.matches.append(Match(t.id, inv.number, "reference"))
                matched_invoices.add(inv.number)
                matched_transactions.add(t.id)
                break

    for t in incoming:
        if t.id in matched_transactions:
            continue
        candidates = []
        for inv in open_invoices:
            if inv.number in matched_invoices:
                continue
            latest = inv.due_date + timedelta(days=window_days)
            if balances[inv.number] == t.amount and inv.issue_date <= t.booked_on <= latest:
                candidates.append(inv)
        if candidates:
            best = min(candidates, key=lambda inv: (inv.issue_date, inv.number))
            result.matches.append(Match(t.id, best.number, "amount"))
            matched_invoices.add(best.number)
            matched_transactions.add(t.id)

    result.unmatched_transactions = [t.id for t in incoming if t.id not in matched_transactions]
    result.unmatched_invoices = [inv.number for inv in open_invoices if inv.number not in matched_invoices]
    return result
