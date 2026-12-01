"""Application settings, loaded from environment variables (12-factor).

Two database URLs are used on purpose:
- DATABASE_URL: the runtime app role (`stockmind_app`), which is subject to Row-Level Security.
- DATABASE_MIGRATION_URL: the schema owner, used only by Alembic and the `db-init` CLI.
"""

from __future__ import annotations

from functools import cached_property
from ipaddress import IPv4Network, IPv6Network, ip_network
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_SECRET = "CHANGE_ME_TO_A_RANDOM_64_CHAR_HEX_STRING"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # ── Application ──────────────────────────────────────────────────────────
    APP_NAME: str = "StockMind AI"
    APP_ENV: Literal["development", "test", "production"] = "development"
    LOG_LEVEL: str = "INFO"
    LOG_FORMAT: Literal["json", "console"] = "json"
    API_V1_PREFIX: str = "/api/v1"
    ENABLE_API_DOCS: bool = True
    FRONTEND_URL: str = "http://localhost:3000"

    # ── Database ─────────────────────────────────────────────────────────────
    DATABASE_URL: str = (
        "postgresql+asyncpg://stockmind_app:stockmind_app_dev_pass@localhost:5432/stockmind"
    )
    DATABASE_MIGRATION_URL: str = (
        "postgresql+psycopg://stockmind:stockmind_dev_pass@localhost:5432/stockmind"
    )
    APP_DB_ROLE: str = "stockmind_app"
    APP_DB_PASSWORD: str = "stockmind_app_dev_pass"
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 10
    SQL_ECHO: bool = False

    # ── Redis ────────────────────────────────────────────────────────────────
    REDIS_URL: str = "redis://localhost:6379/0"

    # ── Auth ─────────────────────────────────────────────────────────────────
    SECRET_KEY: str = DEFAULT_SECRET
    JWT_ALGORITHM: str = "HS256"
    JWT_ISSUER: str = "stockmind"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(15, ge=1, le=60)
    REFRESH_TOKEN_EXPIRE_DAYS: int = Field(7, ge=1, le=30)
    PASSWORD_RESET_EXPIRE_MINUTES: int = Field(30, ge=5, le=120)
    COOKIE_SECURE: bool | None = None  # None → True except in development/test
    COOKIE_SAMESITE: Literal["lax", "strict"] = "lax"
    COOKIE_DOMAIN: str | None = None

    # ── HTTP ─────────────────────────────────────────────────────────────────
    CORS_ORIGINS: list[str] = []  # empty: same-origin only (browser goes through the Next.js proxy)
    TRUSTED_PROXIES: list[str] = ["127.0.0.1/32", "::1/128"]

    # ── Rate limiting ────────────────────────────────────────────────────────
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_FAIL_OPEN: bool = True
    RATE_LIMIT_AUTH_PER_MINUTE: int = 10  # per client IP, on login/register/password reset
    RATE_LIMIT_REFRESH_PER_MINUTE: int = 30  # per client IP
    RATE_LIMIT_LOGIN_PER_ACCOUNT: int = 10  # per email, per LOGIN_ACCOUNT_WINDOW_SECONDS
    LOGIN_ACCOUNT_WINDOW_SECONDS: int = 900
    RATE_LIMIT_API_PER_MINUTE: int = 120  # per authenticated user

    # ── AI (Phase 7+) ────────────────────────────────────────────────────────
    # Demo data (Phase 3): `db-init` seeds the synthetic textile organisation once.
    SEED_DEMO_ON_INIT: bool = False
    DEMO_USER_PASSWORD: str = ""  # empty: a random one is generated and printed
    OPENAI_API_KEY: str = ""
    LLM_MODEL: str = ""

    @model_validator(mode="after")
    def _check_production_safety(self) -> Settings:
        if self.APP_ENV == "production":
            problems = []
            if self.SECRET_KEY == DEFAULT_SECRET or len(self.SECRET_KEY) < 32:
                problems.append(
                    "SECRET_KEY must be set to a random value of at least 32 characters"
                )
            if self.COOKIE_SECURE is False:
                problems.append("COOKIE_SECURE cannot be false in production")
            if self.APP_DB_PASSWORD == "stockmind_app_dev_pass":
                problems.append("APP_DB_PASSWORD must not use the development default")
            if problems:
                raise ValueError("Unsafe production configuration: " + "; ".join(problems))
        return self

    @property
    def cookie_secure(self) -> bool:
        if self.COOKIE_SECURE is not None:
            return self.COOKIE_SECURE
        return self.APP_ENV == "production"

    @property
    def is_dev_like(self) -> bool:
        return self.APP_ENV in ("development", "test")

    @cached_property
    def trusted_proxy_networks(self) -> list[IPv4Network | IPv6Network]:
        return [ip_network(cidr, strict=False) for cidr in self.TRUSTED_PROXIES]


settings = Settings()
