from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Select, UnaryExpression, select
from sqlalchemy.orm import Session

from app.errors import Conflict, NotFound, ValidationFailed
from app.models import Product, Review, User
from app.pagination import PageParams, paginate
from app.schemas import ProductIn, ProductUpdate, ReviewIn
from app.services import audit

SORTS: dict[str, UnaryExpression[Any]] = {
    "id": Product.id.asc(),
    "price": Product.price_cents.asc(),
    "-price": Product.price_cents.desc(),
    "name": Product.name.asc(),
    "-created": Product.created_at.desc(),
}


def product_query(
    *,
    q: str | None = None,
    category: str | None = None,
    min_price_cents: int | None = None,
    max_price_cents: int | None = None,
    include_inactive: bool = False,
) -> Select[Any]:
    query = select(Product)
    if not include_inactive:
        query = query.where(Product.is_active.is_(True))
    if q:
        pattern = f"%{q.strip().lower()}%"
        query = query.where(Product.name.ilike(pattern) | Product.description.ilike(pattern))
    if category:
        query = query.where(Product.category == category)
    if min_price_cents is not None:
        query = query.where(Product.price_cents >= min_price_cents)
    if max_price_cents is not None:
        query = query.where(Product.price_cents <= max_price_cents)
    return query


def list_products(
    db: Session,
    params: PageParams,
    *,
    sort: str = "id",
    q: str | None = None,
    category: str | None = None,
    min_price_cents: int | None = None,
    max_price_cents: int | None = None,
    include_inactive: bool = False,
) -> tuple[list[Product], int]:
    if sort not in SORTS:
        raise ValidationFailed(f"unknown sort {sort!r}; use one of {', '.join(SORTS)}", code="invalid_sort")
    query = product_query(
        q=q,
        category=category,
        min_price_cents=min_price_cents,
        max_price_cents=max_price_cents,
        include_inactive=include_inactive,
    )
    order = SORTS[sort]
    query = query.order_by(order, Product.id.asc()) if sort != "id" else query.order_by(order)
    return paginate(db, query, params)


def get_product(db: Session, product_id: int, *, include_inactive: bool = False) -> Product:
    product = db.get(Product, product_id)
    if product is None or (not product.is_active and not include_inactive):
        raise NotFound("product not found")
    return product


def create_product(db: Session, data: ProductIn, *, actor: User, now: datetime) -> Product:
    if db.scalar(select(Product).where(Product.sku == data.sku)) is not None:
        raise Conflict(f"sku {data.sku} already exists", code="sku_taken")
    product = Product(**data.model_dump(), is_active=True, created_at=now)
    db.add(product)
    db.flush()
    audit.record(
        db, actor_id=actor.id, action="product.created", entity="product", entity_id=product.id, now=now
    )
    return product


def update_product(
    db: Session, product: Product, data: ProductUpdate, *, actor: User, now: datetime
) -> Product:
    changes = data.model_dump(exclude_unset=True)
    for field, value in changes.items():
        setattr(product, field, value)
    audit.record(
        db,
        actor_id=actor.id,
        action="product.updated",
        entity="product",
        entity_id=product.id,
        now=now,
        details=",".join(sorted(changes)),
    )
    return product


def archive_product(db: Session, product: Product, *, actor: User, now: datetime) -> None:
    product.is_active = False
    audit.record(
        db, actor_id=actor.id, action="product.archived", entity="product", entity_id=product.id, now=now
    )


def add_review(db: Session, product: Product, user: User, data: ReviewIn, *, now: datetime) -> Review:
    existing = db.scalar(select(Review).where(Review.product_id == product.id, Review.user_id == user.id))
    if existing is not None:
        raise Conflict("you already reviewed this product", code="already_reviewed")
    review = Review(
        product_id=product.id, user_id=user.id, rating=data.rating, body=data.body.strip(), created_at=now
    )
    db.add(review)
    db.flush()
    return review


def list_reviews(db: Session, product: Product) -> list[Review]:
    return list(db.scalars(select(Review).where(Review.product_id == product.id).order_by(Review.id)))
