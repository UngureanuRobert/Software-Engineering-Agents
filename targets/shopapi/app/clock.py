"""The application's clock.

Application code must call :func:`now` instead of ``datetime.now()`` or ``time.time()``, so that tests
can freeze and advance time deterministically.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

_frozen: datetime | None = None


def now() -> datetime:
    """Current time, timezone-aware UTC."""
    if _frozen is not None:
        return _frozen
    return datetime.now(UTC)


def freeze(at: datetime) -> None:
    """Stop the clock at ``at`` (must be timezone-aware)."""
    global _frozen
    if at.tzinfo is None:
        raise ValueError("clock.freeze() needs a timezone-aware datetime")
    _frozen = at.astimezone(UTC)


def advance(seconds: float) -> None:
    """Move a frozen clock forward."""
    global _frozen
    if _frozen is None:
        raise RuntimeError("clock.advance() needs a frozen clock; call clock.freeze() first")
    _frozen = _frozen + timedelta(seconds=seconds)


def unfreeze() -> None:
    global _frozen
    _frozen = None


def is_frozen() -> bool:
    return _frozen is not None
