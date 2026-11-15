from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy.orm import Session

from app.config import Settings
from app.deps import get_current_user, get_db, get_settings
from app.models import User
from app.services import invoices, orders

router = APIRouter(tags=["invoices"])


@router.get("/orders/{order_id}/invoice", response_class=PlainTextResponse)
def order_invoice(
    order_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PlainTextResponse:
    order = orders.get_order(db, order_id, user)
    invoices.write_invoice(order, settings)
    return PlainTextResponse(invoices.render_invoice(order, settings))


@router.get("/invoices/{filename}")
def download_invoice(
    filename: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Response:
    # the invoice belongs to an order the caller must be allowed to see
    orders.get_order(db, invoices.order_id_from_filename(filename), user)
    content = invoices.read_invoice(settings, filename)
    return Response(
        content=content,
        media_type="text/plain",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
