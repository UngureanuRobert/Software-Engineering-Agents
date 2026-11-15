# Contributing to shopapi

## Conventions

- **Time**: never call `datetime.now()`, `datetime.utcnow()` or `time.time()` in application code. Use
  `app.clock.now()` (timezone-aware UTC). Tests control time with `clock.freeze(...)` / `clock.advance(seconds)`.
- **State**: anything that must live for the lifetime of the application (caches, counters, limiters) belongs on
  `app.state`, created in `create_app()`. Module-level mutable state leaks between tests and between app instances.
- **Errors**: raise subclasses of `app.errors.AppError`; the handler turns them into
  `{"error": {"code": ..., "message": ...}}` with the right status code. Do not raise `HTTPException` in services.
- **Layers**: routers parse input and call services; services hold the business rules and write to the database.
- **Money**: integer cents everywhere (`*_cents` fields). Rounding happens once, on the final amount, half-up.
- **Client address**: the client IP is `request.client.host`. There is no proxy in front of the API, so do not trust
  `X-Forwarded-For`.
- **Database changes**: every model change needs an Alembic migration with a working `downgrade()`.
- **Dependencies**: adding or upgrading a dependency needs a maintainer's approval; pin it in `requirements.txt`.

## Tests

- `pytest` runs the whole suite; every bug fix comes with a regression test and every feature with tests for its
  acceptance criteria.
- Use the fixtures in `tests/conftest.py`: `client`, `db`, `make_user`, `auth_headers`, `admin_headers`,
  `make_product`, `frozen_clock`.
- Do not weaken or delete existing tests to make a change pass. If a behaviour change makes a test obsolete, say so in
  the pull request.

## Checks

```bash
ruff check app tests
ruff format --check app tests
mypy
pytest
```
