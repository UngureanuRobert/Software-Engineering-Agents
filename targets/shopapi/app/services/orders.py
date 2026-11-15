from __future__ import annotations

from collections import OrderedDict
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.config import Settings
from app.errors import Conflict, NotFound, ValidationFailed
from app.models import Order, OrderItem, Product, User
from app.pagination import PageParams, paginate
from app.schemas import OrderIn
from app.services import audit, coupons, inventory, pricing

STATUSES = ("placed", "paid", "shipped", "cancelled")
CANCELLABLE = ("placed", "paid")
NEXT_STATUS = {"placed": "paid", "paid": "shipped"}


def place_order(db: Session, user: User, data: OrderIn, *, settings: Settings, now: datetime) -> Order:
    quantities: OrderedDict[int, int] = OrderedDict()
    for item in data.items:
        quantities[item.product_id] = quantities.get(item.product_id, 0) + item.quantity

    products: dict[int, Product] = {}
    lines: list[pricing.Line] = []
    for product_id, quantity in quantities.items():
        product = db.get(Product, product_id)
        if product is None or not product.is_active:
            raise NotFound(f"product {product_id} not found")
        products[product_id] = product
        lines.append(
            pricing.Line(product_id=product_id, quantity=quantity, unit_price_cents=product.price_cents)
        )

    subtotal = pricing.subtotal(lines)
    coupon = None
    if data.coupon_code:
        coupon = coupons.validate_coupon(db, data.coupon_code, subtotal_cents=subtotal, now=now)
    totals = pricing.compute_totals(
        lines, coupon=coupons.terms(coupon) if coupon else None, tax_rate_bps=settings.tax_rate_bps
    )

    for line in lines:
        inventory.reserve(products[line.product_id], line.quantity)
    if coupon is not None:
        coupons.redeem(coupon)

    order = Order(
        user_id=user.id,
        status="placed",
        currency=settings.currency,
        subtotal_cents=totals.subtotal_cents,
        discount_cents=totals.discount_cents,
        tax_cents=totals.tax_cents,
        total_cents=totals.total_cents,
        coupon_code=coupon.code if coupon else None,
        created_at=now,
        items=[
            OrderItem(
                product_id=line.product_id, quantity=line.quantity, unit_price_cents=line.unit_price_cents
            )
            for line in lines
        ],
    )
    db.add(order)
    db.flush()
    audit.record(db, actor_id=user.id, action="order.placed", entity="order", entity_id=order.id, now=now)
    return order


def get_order(db: Session, order_id: int, user: User) -> Order:
    """The order, if it exists and ``user`` may see it (its owner or an administrator)."""
    order = db.get(Order, order_id)
    if order is None or (order.user_id != user.id and user.role != "admin"):
        raise NotFound("order not found")
    return order


def list_orders(db: Session, user: User, params: PageParams) -> tuple[list[Order], int]:
    query = (
        select(Order)
        .where(Order.user_id == user.id)
        .options(selectinload(Order.items))
        .order_by(Order.id.desc())
    )
    return paginate(db, query, params)


def list_all_orders(
    db: Session, params: PageParams, *, status: str | None = None, user_id: int | None = None
) -> tuple[list[Order], int]:
    query = select(Order).options(selectinload(Order.items)).order_by(Order.id.desc())
    if status is not None:
        if status not in STATUSES:
            raise ValidationFailed(f"unknown status {status!r}")
        query = query.where(Order.status == status)
    if user_id is not None:
        query = query.where(Order.user_id == user_id)
    return paginate(db, query, params)


def cancel_order(db: Session, order_id: int, user: User, *, now: datetime) -> Order:
    order = get_order(db, order_id, user)
    if order.status == "cancelled":
        raise Conflict("order already cancelled", code="already_cancelled")
    if order.status not in CANCELLABLE:
        raise Conflict(f"a {order.status} order cannot be cancelled", code="not_cancellable")
    for item in order.items:
        inventory.release(item.product, item.quantity)
    order.status = "cancelled"
    order.cancelled_at = now
    audit.record(db, actor_id=user.id, action="order.cancelled", entity="order", entity_id=order.id, now=now)
    return order


def advance_status(db: Session, order_id: int, new_status: str, *, actor: User, now: datetime) -> Order:
    order = get_order(db, order_id, actor)
    if NEXT_STATUS.get(order.status) != new_status:
        raise Conflict(f"cannot move a {order.status} order to {new_status}", code="invalid_transition")
    order.status = new_status
    audit.record(
        db, actor_id=actor.id, action=f"order.{new_status}", entity="order", entity_id=order.id, now=now
    )
    return order
