"""VAT rules per region and tax code, with exemptions for qualifying customers."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from ledgerlib.errors import UnknownTaxRule

EU_REGIONS = frozenset({"AT", "BE", "DE", "ES", "FR", "IT", "NL", "PL", "RO"})


@dataclass
class TaxTable:
    rates: dict[tuple[str, str], Decimal] = field(default_factory=dict)
    exemption_regions: frozenset[str] = EU_REGIONS

    def add_rule(self, region: str, code: str, rate: Decimal | str) -> None:
        self.rates[(region.upper(), code.lower())] = Decimal(rate)

    def rate_for(self, region: str, code: str) -> Decimal:
        try:
            return self.rates[(region.upper(), code.lower())]
        except KeyError as exc:
            raise UnknownTaxRule(f"no {code!r} tax rule for region {region!r}") from exc

    def allows_exemption(self, region: str) -> bool:
        """Reverse-charge exemptions only exist for customers registered in an EU region."""
        return region.upper() in self.exemption_regions

    def effective_rate(self, region: str, code: str, *, exempt: bool) -> Decimal:
        if exempt and self.allows_exemption(region):
            return Decimal(0)
        return self.rate_for(region, code)


def default_tax_table() -> TaxTable:
    table = TaxTable()
    for region, standard, reduced in (
        ("DE", "0.19", "0.07"),
        ("FR", "0.20", "0.055"),
        ("RO", "0.19", "0.09"),
        ("NL", "0.21", "0.09"),
        ("AT", "0.20", "0.10"),
        ("GB", "0.20", "0.05"),
        ("CH", "0.081", "0.026"),
    ):
        table.add_rule(region, "standard", standard)
        table.add_rule(region, "reduced", reduced)
        table.add_rule(region, "zero", "0")
    return table
