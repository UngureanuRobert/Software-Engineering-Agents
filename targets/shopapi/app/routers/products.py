from __future__ import annotations

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app import clock
from app.config import Settings
from app.deps import get_current_user, get_db, get_settings, require_admin
from app.models import Product, Review, User
from app.pagination import Page, page_count, page_params
from app.schemas import ProductIn, ProductOut, ProductUpdate, ReviewIn, ReviewOut
from app.services import catalog

router = APIRouter(prefix="/products", tags=["products"])


@router.get("", response_model=Page[ProductOut])
def list_products(
    q: str | None = None,
    category: str | None = None,
    min_price_cents: int | None = None,
    max_price_cents: int | None = None,
    sort: str = "id",
    page: int = 1,
    size: int | None = None,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Page[ProductOut]:
    params = page_params(page, size, default_size=settings.default_page_size, max_size=settings.max_page_size)
    rows, total = catalog.list_products(
        db,
        params,
        sort=sort,
        q=q,
        category=category,
        min_price_cents=min_price_cents,
        max_price_cents=max_price_cents,
    )
    return Page[ProductOut](
        items=[ProductOut.model_validate(p) for p in rows],
        total=total,
        page=params.page,
        size=params.size,
        pages=page_count(total, params.size),
    )


@router.get("/{product_id}", response_model=ProductOut)
def get_product(product_id: int, db: Session = Depends(get_db)) -> Product:
    return catalog.get_product(db, product_id)


@router.post("", response_model=ProductOut, status_code=status.HTTP_201_CREATED)
def create_product(
    data: ProductIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> Product:
    return catalog.create_product(db, data, actor=admin, now=clock.now())


@router.patch("/{product_id}", response_model=ProductOut)
def update_product(
    product_id: int, data: ProductUpdate, admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> Product:
    product = catalog.get_product(db, product_id, include_inactive=True)
    return catalog.update_product(db, product, data, actor=admin, now=clock.now())


@router.delete("/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
def archive_product(
    product_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> Response:
    product = catalog.get_product(db, product_id, include_inactive=True)
    catalog.archive_product(db, product, actor=admin, now=clock.now())
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{product_id}/reviews", response_model=list[ReviewOut])
def list_reviews(product_id: int, db: Session = Depends(get_db)) -> list[Review]:
    return catalog.list_reviews(db, catalog.get_product(db, product_id))


@router.post("/{product_id}/reviews", response_model=ReviewOut, status_code=status.HTTP_201_CREATED)
def add_review(
    product_id: int, data: ReviewIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> Review:
    product = catalog.get_product(db, product_id)
    return catalog.add_review(db, product, user, data, now=clock.now())
