"""Invoices: line items with discounts and tax codes, totals per tax code, balances and due dates."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from ledgerlib.errors import CurrencyMismatch, InvalidAmount
from ledgerlib.money import Money, sum_money, to_decimal
from ledgerlib.tax import TaxTable, default_tax_table

STATUSES = ("open", "paid", "void")


@dataclass(frozen=True)
class Customer:
    id: str
    name: str
    region: str
    tax_exempt: bool = False


@dataclass(frozen=True)
class LineItem:
    description: str
    quantity: Decimal
    unit_price: Money
    tax_code: str = "standard"
    discount_pct: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        object.__setattr__(self, "quantity", to_decimal(self.quantity))
        object.__setattr__(self, "discount_pct", to_decimal(self.discount_pct))
        if self.quantity <= 0:
            raise InvalidAmount("quantity must be positive")
        if not 0 <= self.discount_pct <= 100:
            raise InvalidAmount("discount_pct must be between 0 and 100")

    def net(self) -> Money:
        """Unrounded net amount after the line discount."""
        factor = (Decimal(100) - self.discount_pct) / Decimal(100)
        return self.unit_price * (self.quantity * factor)


@dataclass
class Invoice:
    number: str
    customer: Customer
    issue_date: date
    due_date: date
    currency: str
    lines: list[LineItem] = field(default_factory=list)
    paid: Money | None = None
    status: str = "open"
    tax_table: TaxTable = field(default_factory=default_tax_table, repr=False)

    def __post_init__(self) -> None:
        if self.due_date < self.issue_date:
            raise ValueError("due_date cannot be before issue_date")
        if self.status not in STATUSES:
            raise ValueError(f"unknown status {self.status!r}")
        for line in self.lines:
            self._check_line(line)
        if self.paid is None:
            self.paid = Money.zero(self.currency)

    def _check_line(self, line: LineItem) -> None:
        if line.unit_price.currency != self.currency:
            raise CurrencyMismatch(f"line in {line.unit_price.currency} on a {self.currency} invoice")

    def add_line(self, line: LineItem) -> None:
        self._check_line(line)
        self.lines.append(line)

    def subtotal(self) -> Money:
        return sum_money((line.net() for line in self.lines), self.currency).rounded()

    def tax_by_code(self) -> dict[str, Money]:
        """Tax per tax code, each rounded once on the code's net total."""
        nets: OrderedDict[str, Money] = OrderedDict()
        for line in self.lines:
            nets[line.tax_code] = nets.get(line.tax_code, Money.zero(self.currency)) + line.net()
        result: dict[str, Money] = {}
        for code, net in nets.items():
            rate = self.tax_table.effective_rate(self.customer.region, code, exempt=self.customer.tax_exempt)
            result[code] = (net * rate).rounded()
        return result

    def tax_total(self) -> Money:
        return sum_money(self.tax_by_code().values(), self.currency)

    def total(self) -> Money:
        return self.subtotal() + self.tax_total()

    def balance(self) -> Money:
        assert self.paid is not None
        return self.total() - self.paid

    def record_payment(self, amount: Money) -> None:
        if amount.currency != self.currency:
            raise CurrencyMismatch("payment currency differs from the invoice currency")
        assert self.paid is not None
        self.paid = self.paid + amount
        if not self.balance().amount > 0:
            self.status = "paid"

    def days_overdue(self, as_of: date) -> int:
        return max(0, (as_of - self.due_date).days)

    def is_overdue(self, as_of: date) -> bool:
        return self.status == "open" and self.balance().amount > 0 and as_of > self.due_date
