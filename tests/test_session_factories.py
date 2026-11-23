from __future__ import annotations

import pytest
from unittest.mock import MagicMock
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from app.db import session as session_module
from app.db.engine import engine


def test_app_session_factory_is_bound_to_app_engine():
    assert session_module.app_session_factory is session_module.async_session_factory
    assert session_module.app_session_factory.kw["bind"] is engine


def test_platform_session_factory_not_configured_raises():
    original_factory = session_module.platform_session_factory
    try:
        session_module.platform_session_factory = None
        with pytest.raises(RuntimeError) as exc_info:
            session_module.get_platform_session_factory()
        assert "Platform session factory is unavailable" in str(exc_info.value)
    finally:
        session_module.platform_session_factory = original_factory


def test_platform_session_factory_getter_returns_factory():
    dummy_factory = MagicMock(spec=async_sessionmaker)
    original_factory = session_module.platform_session_factory
    try:
        session_module.platform_session_factory = dummy_factory
        factory = session_module.get_platform_session_factory()
        assert factory is dummy_factory
    finally:
        session_module.platform_session_factory = original_factory
