from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ledgerlib import Customer, Invoice, LineItem, Money, default_tax_table


def invoice_for(region: str, exempt: bool, currency: str = "EUR") -> Invoice:
    return Invoice(
        number="INV-1",
        customer=Customer(id="C-77", name="Nordwind GmbH", region=region, tax_exempt=exempt),
        issue_date=date(2026, 3, 1),
        due_date=date(2026, 3, 31),
        currency=currency,
        lines=[LineItem("Service", Decimal(1), Money.of("1000", currency))],
    )


@pytest.mark.parametrize("region", ["DE", "de", "De", "dE"])
def test_exempt_eu_customer_pays_no_vat(region: str) -> None:
    inv = invoice_for(region, exempt=True)
    assert inv.tax_total() == Money.of("0", "EUR")
    assert inv.total() == Money.of("1000.00", "EUR")


@pytest.mark.parametrize("region", ["ch", "CH"])
def test_non_eu_exempt_customer_is_taxed(region: str) -> None:
    assert invoice_for(region, exempt=True, currency="CHF").tax_total() == Money.of("81.00", "CHF")


def test_non_exempt_lowercase_region_is_taxed() -> None:
    assert invoice_for("de", exempt=False).tax_total() == Money.of("190.00", "EUR")


def test_table_level() -> None:
    table = default_tax_table()
    assert table.allows_exemption("fr")
    assert table.effective_rate("ro", "standard", exempt=True) == 0
