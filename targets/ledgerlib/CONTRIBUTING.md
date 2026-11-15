# Contributing to ledgerlib

- **No floats.** Amounts and rates are `Decimal` (or `int`/`str` converted with `ledgerlib.money.to_decimal`).
  Passing a float anywhere raises `InvalidAmount`.
- **Round once, at the end.** Keep full precision through arithmetic; quantize with `Money.rounded()` (half-up) for
  invoices and reports. FX conversion is the exception: it rounds half-even (treasury rule).
- **Currencies have different minor units**: JPY has 0 decimals, BHD has 3. Never hardcode two decimals; use
  `Money.exponent` or `get_currency(code).quantum`.
- **Public API**: everything exported from `ledgerlib/__init__.py` is public. Moving code between modules must keep
  the old import paths working.
- **Formatting** goes through `ledgerlib.formatting`, the only module that imports `ledgerfmt`.
- **Dependencies** are pinned in `requirements.txt` and declared in `pyproject.toml`; changing them needs approval.
- Every bug fix comes with a regression test; do not delete or weaken existing tests.

```bash
ruff check ledgerlib tests
ruff format --check ledgerlib tests
mypy
pytest
```
