from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.config import Settings
from app.deps import get_current_user, get_db, get_settings, require_admin
from app.errors import NotFound
from app.models import User
from app.pagination import Page, page_count, page_params, paginate
from app.schemas import UserOut, UserUpdate
from app.services import users

router = APIRouter(prefix="/users", tags=["users"])


@router.get("", response_model=Page[UserOut])
def list_users(
    page: int = 1,
    size: int | None = None,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _admin: User = Depends(require_admin),
) -> Page[UserOut]:
    params = page_params(page, size, default_size=settings.default_page_size, max_size=settings.max_page_size)
    rows, total = paginate(db, select(User).order_by(User.id), params)
    return Page[UserOut](
        items=[UserOut.model_validate(u) for u in rows],
        total=total,
        page=params.page,
        size=params.size,
        pages=page_count(total, params.size),
    )


@router.patch("/me", response_model=UserOut)
def update_me(
    data: UserUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> User:
    return users.update_user(db, user, data, settings=settings, now=clock.now())


@router.get("/{user_id}", response_model=UserOut)
def get_user(user_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> User:
    if user.role != "admin" and user.id != user_id:
        raise NotFound("user not found")
    return users.get_user(db, user_id)


@router.post("/{user_id}/deactivate", response_model=UserOut)
def deactivate(user_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)) -> User:
    target = users.get_user(db, user_id)
    return users.deactivate(db, target, actor=admin, now=clock.now())
