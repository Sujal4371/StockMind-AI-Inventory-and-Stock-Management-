"""FastAPI application factory."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app import __version__
from app.alerts.router import router as alerts_router
from app.auth.org_settings import router as settings_router
from app.auth.router import router as auth_router
from app.auth.users import router as users_router
from app.config import settings
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.core.redis import close_redis, get_redis
from app.database import engine
from app.forecasting.router import router as forecasting_router
from app.inventory.csv_io import router as inventory_csv_router
from app.inventory.router import router as inventory_router
from app.inventory.stock_router import router as stock_router
from app.platform.audit import router as audit_router
from app.platform.jobs import router as jobs_router
from app.procurement.purchase_orders import router as purchase_orders_router
from app.procurement.quotations import router as quotations_router
from app.procurement.receipts import router as receipts_router
from app.procurement.requisitions import router as requisitions_router
from app.procurement.suppliers import router as suppliers_router
from app.production.router import router as production_router
from app.twin.router import router as twin_router

logger = logging.getLogger("stockmind")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    logger.info("StockMind API %s starting (env=%s)", __version__, settings.APP_ENV)
    yield
    await close_redis()
    await engine.dispose()
    logger.info("StockMind API stopped")


def create_app() -> FastAPI:
    configure_logging(settings.LOG_LEVEL, settings.LOG_FORMAT)
    docs = settings.ENABLE_API_DOCS
    app = FastAPI(
        title=settings.APP_NAME,
        version=__version__,
        description="Inventory, procurement and Digital Twin platform. "
        "Monitor → Predict → Simulate → Optimize → Recommend → Approve → Execute.",
        lifespan=lifespan,
        docs_url="/api/docs" if docs else None,
        swagger_ui_oauth2_redirect_url="/api/docs/oauth2-redirect",
        redoc_url=None,
        openapi_url="/api/openapi.json" if docs else None,
    )

    app.add_middleware(RequestContextMiddleware)
    if settings.CORS_ORIGINS:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.CORS_ORIGINS,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=[
                "Content-Type",
                "X-CSRF-Token",
                "Idempotency-Key",
                "X-Request-ID",
                "Authorization",
            ],
        )
    register_error_handlers(app)

    prefix = settings.API_V1_PREFIX
    routers = (
        auth_router,
        users_router,
        settings_router,
        audit_router,
        jobs_router,
        inventory_csv_router,  # before /items/{item_id}, so /items/export.csv isn't an id
        inventory_router,
        stock_router,
        alerts_router,
        suppliers_router,
        quotations_router,
        requisitions_router,
        purchase_orders_router,
        receipts_router,
        production_router,
        forecasting_router,
        twin_router,
    )
    for router in routers:
        app.include_router(router, prefix=prefix)

    @app.get("/health", tags=["Health"], summary="Liveness")
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/health/ready", tags=["Health"], summary="Readiness (database and Redis)")
    async def ready() -> JSONResponse:
        checks = {"database": "ok", "redis": "ok"}
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception:
            logger.exception("Readiness: database check failed")
            checks["database"] = "error"
        try:
            await get_redis().ping()
        except Exception:
            logger.warning("Readiness: redis check failed")
            checks["redis"] = "error"
        # The API works without Redis (rate limiting fails open), so Redis only degrades it.
        healthy = checks["database"] == "ok"
        body = {
            "status": ("ok" if checks["redis"] == "ok" else "degraded")
            if healthy
            else "unavailable",
            "checks": checks,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        return JSONResponse(body, status_code=200 if healthy else 503)

    return app


app = create_app()
