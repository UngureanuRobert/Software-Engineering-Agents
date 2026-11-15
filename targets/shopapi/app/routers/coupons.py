from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.deps import get_db, require_admin
from app.models import Coupon, User
from app.schemas import CouponIn, CouponOut
from app.services import coupons

router = APIRouter(prefix="/coupons", tags=["coupons"])


@router.post("", response_model=CouponOut, status_code=status.HTTP_201_CREATED)
def create_coupon(
    data: CouponIn, _admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> Coupon:
    return coupons.create_coupon(db, data)


@router.get("/{code}", response_model=CouponOut)
def get_coupon(code: str, _admin: User = Depends(require_admin), db: Session = Depends(get_db)) -> Coupon:
    return coupons.get_coupon(db, code)
