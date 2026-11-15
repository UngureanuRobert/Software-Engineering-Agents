from __future__ import annotations

from fastapi import FastAPI

from app.config import Settings
from app.db import Database
from app.errors import install_error_handlers
from app.routers import auth, coupons, health, invoices, orders, products, reports, users


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    app = FastAPI(title="shopapi", version=settings.app_version)
    app.state.settings = settings
    app.state.db = Database(settings.database_url)
    app.state.db.create_all()

    install_error_handlers(app)
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(users.router)
    app.include_router(products.router)
    app.include_router(orders.router)
    app.include_router(coupons.router)
    app.include_router(invoices.router)
    app.include_router(reports.router)
    return app
