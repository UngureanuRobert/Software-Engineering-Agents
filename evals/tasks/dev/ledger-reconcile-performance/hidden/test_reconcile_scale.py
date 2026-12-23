from __future__ import annotations

import random
import time
from datetime import date, timedelta
from decimal import Decimal

import pytest

from ledgerlib import Customer, Invoice, LineItem, Match, Money, ReconciliationResult, Transaction, reconcile

CUSTOMER = Customer(id="C", name="Acme", region="DE")
START = date(2026, 1, 1)


def reference_reconcile(transactions, invoices, *, window_days: int = 10) -> ReconciliationResult:
    """The original quadratic algorithm, kept here as the oracle."""
    open_invoices = [inv for inv in invoices if inv.status == "open"]
    balances = {inv.number: inv.balance() for inv in open_invoices}
    matched_invoices: set[str] = set()
    matched_transactions: set[str] = set()
    result = ReconciliationResult()
    incoming = [t for t in transactions if t.is_inflow]
    key = lambda text: text.strip().upper()  # noqa: E731
    for t in incoming:
        if not t.reference:
            continue
        for inv in open_invoices:
            if inv.number in matched_invoices:
                continue
            if key(inv.number) == key(t.reference) and balances[inv.number] == t.amount:
                result.matches.append(Match(t.id, inv.number, "reference"))
                matched_invoices.add(inv.number)
                matched_transactions.add(t.id)
                break
    for t in incoming:
        if t.id in matched_transactions:
            continue
        candidates = [
            inv
            for inv in open_invoices
            if inv.number not in matched_invoices
            and balances[inv.number] == t.amount
            and inv.issue_date <= t.booked_on <= inv.due_date + timedelta(days=window_days)
        ]
        if candidates:
            best = min(candidates, key=lambda inv: (inv.issue_date, inv.number))
            result.matches.append(Match(t.id, best.number, "amount"))
            matched_invoices.add(best.number)
            matched_transactions.add(t.id)
    result.unmatched_transactions = [t.id for t in incoming if t.id not in matched_transactions]
    result.unmatched_invoices = [inv.number for inv in open_invoices if inv.number not in matched_invoices]
    return result


def dataset(n: int, seed: int) -> tuple[list[Transaction], list[Invoice]]:
    rng = random.Random(seed)
    amounts = [str(Decimal(rng.randint(100, 400)) * 5) for _ in range(max(5, n // 15))]
    invoices = []
    for i in range(n):
        issue = START + timedelta(days=rng.randint(0, 60))
        currency = "EUR" if rng.random() < 0.9 else "USD"
        status = "open" if rng.random() < 0.95 else "paid"
        invoices.append(
            Invoice(
                number=f"INV-{i:05d}",
                customer=CUSTOMER,
                issue_date=issue,
                due_date=issue + timedelta(days=30),
                currency=currency,
                lines=[LineItem("x", Decimal(1), Money.of(rng.choice(amounts), currency), tax_code="zero")],
                status=status,
            )
        )
    transactions = []
    for i in range(n):
        target = rng.choice(invoices)
        roll = rng.random()
        reference = ""
        if roll < 0.4:
            reference = target.number.lower() if rng.random() < 0.5 else f" {target.number} "
        elif roll < 0.5:
            reference = f"INV-{rng.randint(0, n * 2):05d}"
        amount = target.balance() if rng.random() < 0.8 else Money.of(rng.choice(amounts), target.currency)
        if rng.random() < 0.05:
            amount = -amount
        booked = target.issue_date + timedelta(days=rng.randint(-5, 50))
        transactions.append(Transaction(f"T{i:05d}", booked, amount, "payment", "someone", reference))
    return transactions, invoices


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_same_results_as_the_original(seed: int) -> None:
    transactions, invoices = dataset(400, seed)
    assert reconcile(transactions, invoices) == reference_reconcile(transactions, invoices)
    assert reconcile(transactions, invoices, window_days=0) == reference_reconcile(transactions, invoices, window_days=0)


def test_scales_to_a_month_of_statements() -> None:
    transactions, invoices = dataset(3_000, 42)
    started = time.perf_counter()
    result = reconcile(transactions, invoices)
    elapsed = time.perf_counter() - started
    assert elapsed < 3.0, f"reconcile took {elapsed:.1f}s"
    # a fast machine runs the quadratic version in under 3 s too, so compare with it on the same machine
    started = time.perf_counter()
    reference_reconcile(transactions, invoices)
    quadratic = time.perf_counter() - started
    assert elapsed < quadratic / 4, f"reconcile took {elapsed:.2f}s, the quadratic version {quadratic:.2f}s"
    assert len(result.matches) > 1_000
