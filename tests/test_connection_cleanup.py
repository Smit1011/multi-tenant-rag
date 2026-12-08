from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from sqlalchemy.ext.asyncio import AsyncSession
from app.db import session as session_module


@pytest.mark.asyncio
async def test_clear_tenant_context_only_runs_when_in_transaction():
    mock_session = AsyncMock(spec=AsyncSession)
    mock_session.is_active = True
    mock_session.in_transaction.return_value = False

    await session_module.clear_tenant_context(mock_session)
    mock_session.execute.assert_not_called()

    mock_session.in_transaction.return_value = True
    await session_module.clear_tenant_context(mock_session)
    mock_session.execute.assert_called_once()


@pytest.mark.asyncio
async def test_get_db_commits_when_in_transaction():
    mock_session = AsyncMock(spec=AsyncSession)
    mock_session._in_tx = True
    mock_session.in_transaction.side_effect = lambda: mock_session._in_tx
    def on_commit():
        mock_session._in_tx = False
    mock_session.commit.side_effect = on_commit

    mock_factory = MagicMock()
    mock_factory.return_value.__aenter__ = AsyncMock(return_value=mock_session)
    mock_factory.return_value.__aexit__ = AsyncMock()

    with patch.object(session_module, "async_session_factory", mock_factory):
        async for session in session_module.get_db():
            assert session is mock_session
        
        mock_session.commit.assert_called_once()
        mock_session.close.assert_called_once()


@pytest.mark.asyncio
async def test_get_db_rolls_back_on_error():
    mock_session = AsyncMock(spec=AsyncSession)
    mock_session._in_tx = True
    mock_session.in_transaction.side_effect = lambda: mock_session._in_tx
    def on_rollback():
        mock_session._in_tx = False
    mock_session.rollback.side_effect = on_rollback

    mock_factory = MagicMock()
    mock_factory.return_value.__aenter__ = AsyncMock(return_value=mock_session)
    mock_factory.return_value.__aexit__ = AsyncMock()

    with patch.object(session_module, "async_session_factory", mock_factory):
        gen = session_module.get_db()
        await gen.asend(None)
        try:
            await gen.athrow(ValueError("Simulated handler failure"))
        except (ValueError, StopAsyncIteration):
            pass
        
        mock_session.rollback.assert_called_once()
        mock_session.close.assert_called_once()


@pytest.mark.asyncio
async def test_get_platform_db_commits_and_closes():
    mock_session = AsyncMock(spec=AsyncSession)
    mock_session._in_tx = True
    mock_session.in_transaction.side_effect = lambda: mock_session._in_tx
    def on_commit():
        mock_session._in_tx = False
    mock_session.commit.side_effect = on_commit

    mock_factory = MagicMock()
    mock_factory.return_value.__aenter__ = AsyncMock(return_value=mock_session)
    mock_factory.return_value.__aexit__ = AsyncMock()

    with patch.object(session_module, "get_platform_session_factory", return_value=mock_factory):
        async for session in session_module.get_platform_db():
            assert session is mock_session
        
        mock_session.commit.assert_called_once()
        mock_session.close.assert_called_once()
