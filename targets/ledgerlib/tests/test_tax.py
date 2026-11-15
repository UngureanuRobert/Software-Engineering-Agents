from __future__ import annotations

from decimal import Decimal

import pytest

from ledgerlib import TaxTable, UnknownTaxRule, default_tax_table


def test_default_rates() -> None:
    table = default_tax_table()
    assert table.rate_for("DE", "standard") == Decimal("0.19")
    assert table.rate_for("fr", "REDUCED") == Decimal("0.055")
    assert table.rate_for("RO", "zero") == 0


def test_unknown_rule() -> None:
    with pytest.raises(UnknownTaxRule):
        default_tax_table().rate_for("US", "standard")


def test_exemption_regions() -> None:
    table = default_tax_table()
    assert table.allows_exemption("DE")
    assert not table.allows_exemption("CH")
    assert table.effective_rate("DE", "standard", exempt=True) == 0
    assert table.effective_rate("DE", "standard", exempt=False) == Decimal("0.19")
    assert table.effective_rate("CH", "standard", exempt=True) == Decimal("0.081")


def test_custom_table() -> None:
    table = TaxTable(exemption_regions=frozenset())
    table.add_rule("de", "Standard", "0.16")
    assert table.rate_for("DE", "standard") == Decimal("0.16")
    assert table.effective_rate("DE", "standard", exempt=True) == Decimal("0.16")
