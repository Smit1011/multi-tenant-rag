from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1 import (
    audit,
    auth,
    conversations,
    document_acl,
    documents,
    folders,
    group_members,
    groups,
    invites,
    platform,
    platform_stats,
    query,
    tenants,
)
from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.core.rate_limit import setup_rate_limiting
from app.db.engine import dispose_engines, engine
from app.db.session import check_db_connection
from app.middleware.request_id import RequestIdMiddleware

settings = get_settings()
configure_logging(debug=settings.debug)
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    logger.info("starting %s in %s mode", settings.app_name, settings.app_env)
    # Issue 56 (E-4): Validate production configuration on startup
    settings.validate_production_settings()
    if not settings.is_production and settings.jwt_secret_key.startswith("dev-only"):
        logger.warning("insecure development JWT secret in use; set JWT_SECRET_KEY")
    yield
    await dispose_engines()
    logger.info("shutdown complete")


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.app_name,
        description="Backend API for a permission-aware multi-tenant RAG system",
        version="0.1.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(RequestIdMiddleware)

    # Setup rate limiting
    setup_rate_limiting(app)

    app.include_router(auth.router)
    app.include_router(invites.router)
    app.include_router(platform.router)
    app.include_router(documents.router)
    app.include_router(tenants.router)
    app.include_router(groups.router)
    app.include_router(group_members.router)
    app.include_router(folders.router)
    app.include_router(document_acl.router)
    app.include_router(query.router)
    app.include_router(conversations.router)
    app.include_router(audit.router)
    app.include_router(platform_stats.router)

    @app.get("/", tags=["system"])
    async def root() -> dict[str, str]:
        return {"message": f"{settings.app_name} API is running"}

    @app.get("/health", tags=["system"])
    async def health() -> dict[str, str]:
        try:
            await check_db_connection()
        except Exception as exc:  # noqa: BLE001 - report any connectivity failure
            logger.error("database health check failed: %s", exc)
            raise HTTPException(
                status_code=503,
                detail={"status": "degraded", "db": "unavailable"},
            ) from exc
        return {"status": "ok", "db": "ok"}

    @app.get("/health/ready", tags=["system"])
    async def health_ready() -> dict[str, str]:
        """Readiness check - verifies database and critical dependencies."""
        try:
            await check_db_connection()
        except Exception as exc:  # noqa: BLE001
            logger.error("database readiness check failed: %s", exc)
            raise HTTPException(
                status_code=503,
                detail={"status": "not ready", "db": "unavailable"},
            ) from exc
        return {"status": "ready", "db": "ok"}

    return app


app = create_app()
