from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.config import Settings
from app.deps import get_db, get_settings, require_admin
from app.models import User
from app.schemas import SalesReport
from app.services import reports

router = APIRouter(prefix="/admin/reports", tags=["reports"])


@router.get("/sales", response_model=SalesReport)
def sales(
    start: date,
    end: date,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> SalesReport:
    return reports.sales_summary(db, start, end, currency=settings.currency)
