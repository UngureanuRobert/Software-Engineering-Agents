from __future__ import annotations

from collections.abc import Iterator

from fastapi import Depends, Header, Request
from sqlalchemy.orm import Session

from app import clock
from app.config import Settings
from app.db import Database
from app.errors import Forbidden, Unauthorized
from app.models import User
from app.security import decode_access_token


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_database(request: Request) -> Database:
    database: Database = request.app.state.db
    return database


def get_db(database: Database = Depends(get_database)) -> Iterator[Session]:
    with database.session() as session:
        yield session


def get_current_user(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> User:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise Unauthorized("missing bearer token")
    claims = decode_access_token(authorization.split(" ", 1)[1], secret=settings.secret_key, now=clock.now())
    user = db.get(User, claims.user_id)
    if user is None or not user.is_active:
        raise Unauthorized("unknown or inactive user")
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise Forbidden("administrators only")
    return user
