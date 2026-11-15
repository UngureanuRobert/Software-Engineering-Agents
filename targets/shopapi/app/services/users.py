from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.errors import Conflict, NotFound, Unauthorized, ValidationFailed
from app.models import User
from app.schemas import RegisterIn, UserUpdate
from app.security import hash_password, verify_password
from app.services import audit


def normalize_email(email: str) -> str:
    return email.strip().lower()


def _check_password(password: str, settings: Settings) -> None:
    if len(password) < settings.min_password_length:
        raise ValidationFailed(f"password must have at least {settings.min_password_length} characters")


def register(
    db: Session, data: RegisterIn, *, settings: Settings, now: datetime, role: str = "customer"
) -> User:
    email = normalize_email(data.email)
    if "@" not in email or email.startswith("@") or email.endswith("@"):
        raise ValidationFailed("invalid email address")
    _check_password(data.password, settings)
    if db.scalar(select(User).where(User.email == email)) is not None:
        raise Conflict("email already registered", code="email_taken")
    user = User(
        email=email,
        password_hash=hash_password(data.password, settings.password_iterations),
        full_name=data.full_name.strip(),
        role=role,
        is_active=True,
        created_at=now,
    )
    db.add(user)
    db.flush()
    audit.record(db, actor_id=user.id, action="user.registered", entity="user", entity_id=user.id, now=now)
    return user


def authenticate(db: Session, email: str, password: str) -> User:
    user = db.scalar(select(User).where(User.email == normalize_email(email)))
    if user is None or not user.is_active or not verify_password(password, user.password_hash):
        raise Unauthorized("invalid email or password")
    return user


def get_user(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise NotFound("user not found")
    return user


def update_user(db: Session, user: User, data: UserUpdate, *, settings: Settings, now: datetime) -> User:
    if data.full_name is not None:
        user.full_name = data.full_name.strip()
    if data.password is not None:
        _check_password(data.password, settings)
        user.password_hash = hash_password(data.password, settings.password_iterations)
    audit.record(db, actor_id=user.id, action="user.updated", entity="user", entity_id=user.id, now=now)
    return user


def deactivate(db: Session, user: User, *, actor: User, now: datetime) -> User:
    if user.id == actor.id:
        raise Conflict("administrators cannot deactivate themselves")
    user.is_active = False
    audit.record(db, actor_id=actor.id, action="user.deactivated", entity="user", entity_id=user.id, now=now)
    return user
