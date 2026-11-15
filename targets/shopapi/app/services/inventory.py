from __future__ import annotations

from app.errors import InsufficientStock
from app.models import Product


def reserve(product: Product, quantity: int) -> None:
    if quantity < 1:
        raise ValueError("quantity must be positive")
    if product.stock < quantity:
        raise InsufficientStock(f"only {product.stock} of {product.sku} left")
    product.stock -= quantity


def release(product: Product, quantity: int) -> None:
    if quantity < 1:
        raise ValueError("quantity must be positive")
    product.stock += quantity
