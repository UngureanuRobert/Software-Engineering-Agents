# ledgerlib

Accounting building blocks for the finance team's tools:

- `Money` — exact `Decimal` amounts in a known currency (`ledgerlib.currency`), never floats;
- `fx` — dated exchange-rate tables and conversion (banker's rounding to the target currency);
- `invoice` / `tax` — invoices with line discounts, VAT per region and tax code, reverse-charge exemptions;
- `csvio` — bank statement import/export (`standard` and `bank-a` dialects);
- `reconcile` — matching incoming payments to open invoices;
- `reports` — receivables aging and monthly cash summaries, rendered with the internal `ledgerfmt` package;
- `businessdays` — business-day arithmetic with regional public holidays.

```bash
pip install -r requirements.txt
pytest
```

See `CONTRIBUTING.md` before changing anything.
