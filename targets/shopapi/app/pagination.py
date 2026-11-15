from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.errors import ValidationFailed


class Page[T](BaseModel):
    items: list[T]
    total: int
    page: int
    size: int
    pages: int


@dataclass(frozen=True)
class PageParams:
    page: int
    size: int

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.size


def page_params(page: int, size: int | None, *, default_size: int, max_size: int) -> PageParams:
    if page < 1:
        raise ValidationFailed("page must be >= 1")
    size = default_size if size is None else size
    if size < 1 or size > max_size:
        raise ValidationFailed(f"size must be between 1 and {max_size}")
    return PageParams(page=page, size=size)


def paginate(session: Session, query: Select[Any], params: PageParams) -> tuple[list[Any], int]:
    total = session.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0
    rows = list(session.scalars(query.offset(params.offset).limit(params.size)))
    return rows, total


def page_count(total: int, size: int) -> int:
    return max(1, -(-total // size))
