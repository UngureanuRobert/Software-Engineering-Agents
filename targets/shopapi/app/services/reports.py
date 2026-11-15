from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import ValidationFailed
from app.models import Order
from app.schemas import SalesDay, SalesReport

MAX_REPORT_DAYS = 366


def sales_summary(db: Session, start: date, end: date, *, currency: str) -> SalesReport:
    """Orders and revenue per day between ``start`` and ``end`` (inclusive); cancelled orders are excluded."""
    if end < start:
        raise ValidationFailed("end must not be before start")
    if (end - start).days >= MAX_REPORT_DAYS:
        raise ValidationFailed(f"a report covers at most {MAX_REPORT_DAYS} days")
    window_start = datetime.combine(start, time.min, tzinfo=UTC)
    window_end = datetime.combine(end + timedelta(days=1), time.min, tzinfo=UTC)
    query = select(Order).where(
        Order.created_at >= window_start,
        Order.created_at < window_end,
        Order.status != "cancelled",
        Order.currency == currency,
    )
    per_day: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for order in db.scalars(query):
        bucket = per_day[order.created_at.date().isoformat()]
        bucket[0] += 1
        bucket[1] += order.total_cents
    days = [
        SalesDay(day=day, orders=count, revenue_cents=revenue)
        for day, (count, revenue) in sorted(per_day.items())
    ]
    return SalesReport(
        currency=currency,
        orders=sum(d.orders for d in days),
        revenue_cents=sum(d.revenue_cents for d in days),
        days=days,
    )
