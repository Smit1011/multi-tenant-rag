from __future__ import annotations

import pytest
from unittest.mock import MagicMock
from sqlalchemy.ext.asyncio import AsyncEngine
from app.db import engine as engine_module


def test_platform_engine_not_configured_raises():
    original_engine = engine_module.platform_engine
    try:
        engine_module.platform_engine = None
        with pytest.raises(RuntimeError) as exc_info:
            engine_module.get_platform_engine()
        assert "DATABASE_PLATFORM_URL is not configured" in str(exc_info.value)
    finally:
        engine_module.platform_engine = original_engine


def test_platform_engine_getter_returns_engine():
    dummy_engine = MagicMock(spec=AsyncEngine)
    original_engine = engine_module.platform_engine
    try:
        engine_module.platform_engine = dummy_engine
        engine = engine_module.get_platform_engine()
        assert engine is dummy_engine
    finally:
        engine_module.platform_engine = original_engine

