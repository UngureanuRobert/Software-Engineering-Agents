from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditLog


def record(
    db: Session,
    *,
    actor_id: int | None,
    action: str,
    entity: str,
    entity_id: object,
    now: datetime,
    details: str = "",
) -> AuditLog:
    entry = AuditLog(
        actor_id=actor_id,
        action=action,
        entity=entity,
        entity_id=str(entity_id),
        details=details,
        created_at=now,
    )
    db.add(entry)
    return entry


def entries_for(db: Session, entity: str, entity_id: object) -> list[AuditLog]:
    query = select(AuditLog).where(AuditLog.entity == entity, AuditLog.entity_id == str(entity_id))
    return list(db.scalars(query.order_by(AuditLog.id)))
