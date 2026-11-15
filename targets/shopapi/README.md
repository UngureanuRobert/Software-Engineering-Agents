# shopapi

The API behind a small online shop: customer accounts, a product catalog with reviews, carts turned into orders,
coupons, VAT, downloadable invoices and sales reports for administrators.

```bash
pip install -r requirements.txt
uvicorn app.main:create_app --factory --port 8080
pytest
```

Configuration comes from environment variables (`SHOP_DATABASE_URL`, `SHOP_SECRET_KEY`, `SHOP_INVOICE_DIR`, ...), see
`app/config.py`. Schema changes go through Alembic migrations in `migrations/versions`.

## Layout

| Path | Contents |
|---|---|
| `app/main.py` | application factory, routers, error handlers |
| `app/routers/` | HTTP layer: request parsing, auth dependencies, response models |
| `app/services/` | business logic; routers never touch the session directly for writes |
| `app/models.py` | SQLAlchemy models (money is stored as integer cents) |
| `app/schemas.py` | Pydantic request/response models |
| `app/security.py` | password hashing and signed access tokens |
| `app/clock.py` | the application's clock (tests freeze and advance it) |
| `migrations/` | Alembic environment and versions |
| `tests/` | pytest suite; fixtures in `tests/conftest.py` |

See `CONTRIBUTING.md` for the conventions every change must follow.
