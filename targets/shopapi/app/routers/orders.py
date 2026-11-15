from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import clock
from app.config import Settings
from app.deps import get_current_user, get_db, get_settings, require_admin
from app.models import Order, User
from app.pagination import Page, page_count, page_params
from app.schemas import OrderIn, OrderOut
from app.services import orders

router = APIRouter(tags=["orders"])


class StatusChange(BaseModel):
    status: str


@router.post("/orders", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
def place_order(
    data: OrderIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Order:
    return orders.place_order(db, user, data, settings=settings, now=clock.now())


@router.get("/orders", response_model=Page[OrderOut])
def my_orders(
    page: int = 1,
    size: int | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Page[OrderOut]:
    params = page_params(page, size, default_size=settings.default_page_size, max_size=settings.max_page_size)
    rows, total = orders.list_orders(db, user, params)
    return Page[OrderOut](
        items=[OrderOut.model_validate(o) for o in rows],
        total=total,
        page=params.page,
        size=params.size,
        pages=page_count(total, params.size),
    )


@router.get("/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> Order:
    return orders.get_order(db, order_id, user)


@router.post("/orders/{order_id}/cancel", response_model=OrderOut)
def cancel_order(
    order_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> Order:
    return orders.cancel_order(db, order_id, user, now=clock.now())


@router.get("/admin/orders", response_model=Page[OrderOut])
def all_orders(
    status_filter: str | None = Query(default=None, alias="status"),
    user_id: int | None = None,
    page: int = 1,
    size: int | None = None,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Page[OrderOut]:
    params = page_params(page, size, default_size=settings.default_page_size, max_size=settings.max_page_size)
    rows, total = orders.list_all_orders(db, params, status=status_filter, user_id=user_id)
    return Page[OrderOut](
        items=[OrderOut.model_validate(o) for o in rows],
        total=total,
        page=params.page,
        size=params.size,
        pages=page_count(total, params.size),
    )


@router.post("/admin/orders/{order_id}/status", response_model=OrderOut)
def change_status(
    order_id: int, change: StatusChange, admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> Order:
    return orders.advance_status(db, order_id, change.status, actor=admin, now=clock.now())
