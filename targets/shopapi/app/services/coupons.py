from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from app.errors import Conflict, CouponRejected, NotFound
from app.models import Coupon
from app.schemas import CouponIn
from app.services.pricing import CouponTerms


def normalize_code(code: str) -> str:
    return code.strip().upper()


def create_coupon(db: Session, data: CouponIn) -> Coupon:
    code = normalize_code(data.code)
    if db.get(Coupon, code) is not None:
        raise Conflict(f"coupon {code} already exists", code="coupon_exists")
    if data.percent_off == 0 and data.amount_off_cents == 0:
        raise CouponRejected("a coupon needs percent_off or amount_off_cents")
    coupon = Coupon(
        code=code,
        percent_off=data.percent_off,
        amount_off_cents=data.amount_off_cents,
        min_subtotal_cents=data.min_subtotal_cents,
        expires_at=data.expires_at,
        max_redemptions=data.max_redemptions,
        redemptions=0,
        active=True,
    )
    db.add(coupon)
    return coupon


def get_coupon(db: Session, code: str) -> Coupon:
    coupon = db.get(Coupon, normalize_code(code))
    if coupon is None:
        raise NotFound("coupon not found")
    return coupon


def validate_coupon(db: Session, code: str, *, subtotal_cents: int, now: datetime) -> Coupon:
    """Return the coupon if it can be applied to an order with this subtotal, else raise CouponRejected."""
    coupon = db.get(Coupon, normalize_code(code))
    if coupon is None or not coupon.active:
        raise CouponRejected("unknown coupon")
    if coupon.expires_at is not None and now >= coupon.expires_at:
        raise CouponRejected("coupon expired")
    if coupon.max_redemptions is not None and coupon.redemptions >= coupon.max_redemptions:
        raise CouponRejected("coupon fully redeemed")
    if subtotal_cents < coupon.min_subtotal_cents:
        raise CouponRejected("order subtotal below the coupon minimum")
    return coupon


def terms(coupon: Coupon) -> CouponTerms:
    return CouponTerms(percent_off=coupon.percent_off, amount_off_cents=coupon.amount_off_cents)


def redeem(coupon: Coupon) -> None:
    coupon.redemptions += 1
