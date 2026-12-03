from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import get_settings
from app.db.safety import validate_app_database_role

settings = get_settings()
validate_app_database_role(settings.database_url)

_DEFAULT_SERVER_SETTINGS = {
    "idle_in_transaction_session_timeout": "30000",
    "lock_timeout": "10000",
}

engine: AsyncEngine = create_async_engine(
    settings.database_url,
    echo=settings.database_echo,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
    connect_args={"server_settings": _DEFAULT_SERVER_SETTINGS},
)

platform_engine: AsyncEngine | None = (
    create_async_engine(
        settings.database_platform_url,
        echo=settings.database_echo,
        pool_pre_ping=True,
        pool_size=2,
        max_overflow=5,
        connect_args={"server_settings": _DEFAULT_SERVER_SETTINGS},
    )
    if settings.database_platform_url
    else None
)


def get_platform_engine() -> AsyncEngine:
    """Return the platform database engine or raise if not configured."""
    if platform_engine is None:
        raise RuntimeError(
            "DATABASE_PLATFORM_URL is not configured. Platform operations require a dedicated platform connection."
        )
    return platform_engine


async def dispose_engines() -> None:
    """Dispose both application and platform engines on application shutdown."""
    await engine.dispose()
    if platform_engine is not None:
        await platform_engine.dispose()

