from __future__ import annotations

import os
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Settings:
    database_url: str = "sqlite:///./shop.db"
    secret_key: str = "dev-secret-change-me"
    token_ttl_seconds: int = 3600
    password_iterations: int = 200_000
    min_password_length: int = 8
    invoice_dir: str = "./invoices"
    default_page_size: int = 20
    max_page_size: int = 100
    tax_rate_bps: int = 1900
    currency: str = "EUR"
    app_version: str = "1.8.0"

    @classmethod
    def from_env(cls) -> Settings:
        env = os.environ
        base = cls()
        return replace(
            base,
            database_url=env.get("SHOP_DATABASE_URL", base.database_url),
            secret_key=env.get("SHOP_SECRET_KEY", base.secret_key),
            token_ttl_seconds=int(env.get("SHOP_TOKEN_TTL_SECONDS", base.token_ttl_seconds)),
            password_iterations=int(env.get("SHOP_PASSWORD_ITERATIONS", base.password_iterations)),
            invoice_dir=env.get("SHOP_INVOICE_DIR", base.invoice_dir),
            tax_rate_bps=int(env.get("SHOP_TAX_RATE_BPS", base.tax_rate_bps)),
        )
