from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---- accounts ----


class RegisterIn(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=200)
    full_name: str = Field(default="", max_length=120)


class LoginIn(BaseModel):
    email: str
    password: str


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserOut(ORM):
    id: int
    email: str
    full_name: str
    role: str
    is_active: bool
    created_at: datetime


class UserUpdate(BaseModel):
    full_name: str | None = Field(default=None, max_length=120)
    password: str | None = Field(default=None, min_length=1, max_length=200)


# ---- catalog ----


class ProductIn(BaseModel):
    sku: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    category: str = Field(min_length=1, max_length=60)
    price_cents: int = Field(ge=0)
    stock: int = Field(default=0, ge=0)


class ProductUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    category: str | None = Field(default=None, min_length=1, max_length=60)
    price_cents: int | None = Field(default=None, ge=0)
    stock: int | None = Field(default=None, ge=0)
    is_active: bool | None = None


class ProductOut(ORM):
    id: int
    sku: str
    name: str
    description: str
    category: str
    price_cents: int
    stock: int
    is_active: bool


class ReviewIn(BaseModel):
    rating: int = Field(ge=1, le=5)
    body: str = Field(default="", max_length=2000)


class ReviewOut(ORM):
    id: int
    product_id: int
    user_id: int
    rating: int
    body: str
    created_at: datetime


# ---- orders ----


class OrderItemIn(BaseModel):
    product_id: int
    quantity: int = Field(ge=1, le=100)


class OrderIn(BaseModel):
    items: list[OrderItemIn] = Field(min_length=1, max_length=50)
    coupon_code: str | None = None


class OrderItemOut(ORM):
    product_id: int
    quantity: int
    unit_price_cents: int


class OrderOut(ORM):
    id: int
    user_id: int
    status: str
    currency: str
    subtotal_cents: int
    discount_cents: int
    tax_cents: int
    total_cents: int
    coupon_code: str | None
    created_at: datetime
    cancelled_at: datetime | None
    items: list[OrderItemOut]


class CouponIn(BaseModel):
    code: str = Field(min_length=3, max_length=40)
    percent_off: int = Field(default=0, ge=0, le=100)
    amount_off_cents: int = Field(default=0, ge=0)
    min_subtotal_cents: int = Field(default=0, ge=0)
    expires_at: datetime | None = None
    max_redemptions: int | None = Field(default=None, ge=1)


class CouponOut(ORM):
    code: str
    percent_off: int
    amount_off_cents: int
    min_subtotal_cents: int
    expires_at: datetime | None
    max_redemptions: int | None
    redemptions: int
    active: bool


# ---- reports ----


class SalesDay(BaseModel):
    day: str
    orders: int
    revenue_cents: int


class SalesReport(BaseModel):
    currency: str
    orders: int
    revenue_cents: int
    days: list[SalesDay]
