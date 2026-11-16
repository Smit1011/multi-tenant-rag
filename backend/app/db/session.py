from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.engine import engine

async_session_factory = async_sessionmaker(engine, expire_on_commit=False)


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
    """Clear transaction-local tenant context."""
    try:
        await session.execute(text("SELECT set_config('app.tenant_id', '', true)"))
    except Exception:
        pass


async def get_db() -> AsyncIterator[AsyncSession]:
    async with async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            # Clear tenant context after commit/rollback
            try:
                await clear_tenant_context(session)
            except Exception:
                pass


async def check_db_connection() -> None:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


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