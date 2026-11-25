from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.engine import engine, get_platform_engine, platform_engine

async_session_factory = async_sessionmaker(engine, expire_on_commit=False)
app_session_factory = async_session_factory

platform_session_factory: async_sessionmaker[AsyncSession] | None = (
    async_sessionmaker(platform_engine, expire_on_commit=False)
    if platform_engine is not None
    else None
)


def get_platform_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return the platform session factory or raise if not configured."""
    if platform_session_factory is None:
        raise RuntimeError(
            "Platform session factory is unavailable because DATABASE_PLATFORM_URL is not configured."
        )
    return platform_session_factory


async def set_tenant_context(session: AsyncSession, tenant_id: UUID) -> None:
    """Set transaction-local tenant context for RLS policies.
    
    This must be called within an active transaction.
    Uses parameterized set_config() to avoid SQL injection.
    """
    await session.execute(
        text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
        {"tenant_id": str(tenant_id)},
    )


async def clear_tenant_context(session: AsyncSession) -> None:
    """Clear transaction-local tenant context safely."""
    try:
        if session.is_active and session.in_transaction():
            await session.execute(text("SELECT set_config('app.tenant_id', '', true)"))
    except Exception:
        pass


async def get_db() -> AsyncIterator[AsyncSession]:
    async with async_session_factory() as session:
        try:
            yield session
            if session.in_transaction():
                await session.commit()
        except Exception:
            if session.in_transaction():
                await session.rollback()
            raise
        finally:
            if session.in_transaction():
                await session.rollback()
            await session.close()


async def get_platform_db() -> AsyncIterator[AsyncSession]:
    """Dependency providing a dedicated database session authenticated as rag_platform."""
    factory = get_platform_session_factory()
    async with factory() as session:
        try:
            yield session
            if session.in_transaction():
                await session.commit()
        except Exception:
            if session.in_transaction():
                await session.rollback()
            raise
        finally:
            if session.in_transaction():
                await session.rollback()
            await session.close()


async def check_db_connection() -> None:
    async with engine.connect() as connection:
        result = await connection.execute(
            text(
                "SELECT current_user, rolbypassrls, rolsuper "
                "FROM pg_roles "
                "WHERE rolname = current_user"
            )
        )
        row = result.first()
        if row:
            user, bypassrls, is_super = row[0], row[1], row[2]
            if is_super:
                raise RuntimeError(
                    f"Security violation: normal application database connection '{user}' has SUPERUSER privileges."
                )
            if bypassrls:
                raise RuntimeError(
                    f"Security violation: normal application database connection '{user}' has BYPASSRLS enabled. "
                    "Only 'rag_platform' may have BYPASSRLS."
                )
            if user in ("postgres", "rag_migrate", "rag_platform"):
                raise RuntimeError(
                    f"Security violation: normal application database connection cannot use privileged role '{user}'."
                )


class TenantAwareSession:
    """Wrapper for AsyncSession that automatically manages tenant context."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._tenant_id: UUID | None = None

    @property
    def session(self) -> AsyncSession:
        return self._session

    async def set_tenant(self, tenant_id: UUID) -> None:
        self._tenant_id = tenant_id
        # Ensure transaction is started
        if not self._session.in_transaction():
            await self._session.begin()
        await set_tenant_context(self._session, tenant_id)

    async def clear_tenant(self) -> None:
        self._tenant_id = None
        await clear_tenant_context(self._session)

    def __getattr__(self, name: str):
        return getattr(self._session, name)