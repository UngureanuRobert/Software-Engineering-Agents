from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app import clock
from app.config import Settings
from app.deps import get_current_user, get_db, get_settings
from app.models import User
from app.schemas import LoginIn, RegisterIn, TokenOut, UserOut
from app.security import create_access_token
from app.services import users

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def register(
    data: RegisterIn, db: Session = Depends(get_db), settings: Settings = Depends(get_settings)
) -> User:
    return users.register(db, data, settings=settings, now=clock.now())


@router.post("/login", response_model=TokenOut)
def login(
    data: LoginIn, db: Session = Depends(get_db), settings: Settings = Depends(get_settings)
) -> TokenOut:
    user = users.authenticate(db, data.email, data.password)
    token = create_access_token(
        user.id,
        user.role,
        secret=settings.secret_key,
        ttl_seconds=settings.token_ttl_seconds,
        now=clock.now(),
    )
    return TokenOut(access_token=token, expires_in=settings.token_ttl_seconds)


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)) -> User:
    return user
