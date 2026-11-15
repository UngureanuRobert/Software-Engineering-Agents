from __future__ import annotations

import re
from pathlib import Path

from app.config import Settings
from app.errors import NotFound
from app.models import Order
from app.services.pricing import format_cents

INVOICE_NAME = re.compile(r"^INV-(\d{6})\.txt$")


def invoice_filename(order_id: int) -> str:
    return f"INV-{order_id:06d}.txt"


def order_id_from_filename(filename: str) -> int:
    match = INVOICE_NAME.fullmatch(filename)
    if match is None:
        raise NotFound("invoice not found")
    return int(match.group(1))


def render_invoice(order: Order, settings: Settings) -> str:
    rate = settings.tax_rate_bps / 100
    lines = [
        f"INVOICE {invoice_filename(order.id).removesuffix('.txt')}",
        f"Date: {order.created_at.date().isoformat()}",
        f"Customer: {order.user.email}",
        "",
    ]
    for item in order.items:
        line_total = item.quantity * item.unit_price_cents
        lines.append(
            f"{item.quantity:>3} x {item.product.name:<30} {format_cents(item.unit_price_cents):>10} "
            f"{format_cents(line_total):>10}"
        )
    lines += [
        "",
        f"Subtotal: {format_cents(order.subtotal_cents)} {order.currency}",
    ]
    if order.discount_cents:
        lines.append(
            f"Discount ({order.coupon_code}): -{format_cents(order.discount_cents)} {order.currency}"
        )
    lines += [
        f"VAT {rate:g}%: {format_cents(order.tax_cents)} {order.currency}",
        f"Total: {format_cents(order.total_cents)} {order.currency}",
    ]
    return "\n".join(lines) + "\n"


def write_invoice(order: Order, settings: Settings) -> Path:
    directory = Path(settings.invoice_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / invoice_filename(order.id)
    path.write_text(render_invoice(order, settings), encoding="utf-8")
    return path


def read_invoice(settings: Settings, filename: str) -> bytes:
    """Read a stored invoice by file name. Only names produced by invoice_filename() are valid."""
    order_id_from_filename(filename)
    path = Path(settings.invoice_dir) / filename
    if not path.is_file():
        raise NotFound("invoice not found")
    return path.read_bytes()
