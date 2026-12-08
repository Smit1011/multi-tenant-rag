from __future__ import annotations

import os
from unittest.mock import patch
import pytest

from app.core.config import Settings


@pytest.fixture(scope="session", autouse=True)
def create_tables():
    """Override conftest.create_tables to avoid network DB connection for unit tests."""
    yield


def test_issue_53_database_platform_url_config():
    """Issue 53 (E-1): database_platform_url and test_database_platform_url exist and load cleanly."""
    settings = Settings(
        database_platform_url="postgresql+asyncpg://rag_platform:pass@localhost:5432/multi_tenant_rag",
        test_database_platform_url="postgresql+asyncpg://rag_platform:pass@192.168.2.231:5432/multi_tenant_rag_test",
    )
    assert settings.database_platform_url == "postgresql+asyncpg://rag_platform:pass@localhost:5432/multi_tenant_rag"
    assert settings.test_database_platform_url == "postgresql+asyncpg://rag_platform:pass@192.168.2.231:5432/multi_tenant_rag_test"


def test_issue_54_access_token_15_minute_default():
    """Issue 54 (E-2): Access token expire minutes defaults to 15."""
    settings = Settings()
    assert settings.access_token_expire_minutes == 15


def test_issue_55_insecure_secrets_rejected_in_production():
    """Issue 55 (E-3): Insecure development secrets are rejected in production."""
    settings = Settings(
        app_env="production",
        debug=False,
        jwt_secret_key="dev-only-insecure-secret-change-me",
        cors_origins="https://app.example.com",
        database_platform_url="postgresql+asyncpg://rag_platform:pass@prod:5432/rag",
    )
    with pytest.raises(ValueError) as exc:
        settings.validate_production_settings()
    assert "JWT_SECRET_KEY must be a strong secret" in str(exc.value)


def test_issue_56_production_config_validation():
    """Issue 56 (E-4): Validate production configuration requirements."""
    # Debug=True forbidden in production
    settings = Settings(
        app_env="production",
        debug=True,
        jwt_secret_key="a" * 32,
        cors_origins="https://app.example.com",
        database_platform_url="postgresql+asyncpg://rag_platform:pass@prod:5432/rag",
    )
    with pytest.raises(ValueError) as exc:
        settings.validate_production_settings()
    assert "DEBUG must be False in production" in str(exc.value)

    # Missing database_platform_url forbidden in production
    settings2 = Settings(
        app_env="production",
        debug=False,
        jwt_secret_key="a" * 32,
        cors_origins="https://app.example.com",
        database_platform_url=None,
    )
    with pytest.raises(ValueError) as exc:
        settings2.validate_production_settings()
    assert "DATABASE_PLATFORM_URL must be configured in production" in str(exc.value)

    # Valid production settings pass
    valid_settings = Settings(
        app_env="production",
        debug=False,
        jwt_secret_key="a" * 32,
        cors_origins="https://app.example.com",
        database_platform_url="postgresql+asyncpg://rag_platform:pass@prod:5432/rag",
    )
    valid_settings.validate_production_settings()


def test_issue_57_env_var_overrides():
    """Issue 57 (E-5): Verify environment variable overrides take precedence."""
    with patch.dict(os.environ, {"ACCESS_TOKEN_EXPIRE_MINUTES": "45", "DEBUG": "false"}):
        settings = Settings()
        assert settings.access_token_expire_minutes == 45
        assert settings.debug is False


def test_issue_58_alembic_cannot_target_wrong_database():
    """Issue 58 (E-6): Ensure Alembic refuses to target dev or non-test databases."""
    from app.db.safety import require_test_database

    # Reject dev database
    with pytest.raises(RuntimeError) as exc:
        require_test_database(
            "postgresql+asyncpg://rag_migrate:pass@192.168.2.231:5432/multi_tenant_rag",
            "Alembic migration",
            expected_username="rag_migrate",
        )
    assert "unexpected database 'multi_tenant_rag'" in str(exc.value)

    # Reject unexpected role
    with pytest.raises(RuntimeError) as exc:
        require_test_database(
            "postgresql+asyncpg://postgres:pass@192.168.2.231:5432/multi_tenant_rag_test",
            "Alembic migration",
            expected_username="rag_migrate",
        )
    assert "expected role 'rag_migrate'" in str(exc.value)


def test_issue_60_production_cors_and_debug_settings():
    """Issue 60 (E-8): Wildcard CORS is rejected in production."""
    settings = Settings(
        app_env="production",
        debug=False,
        jwt_secret_key="a" * 32,
        cors_origins="*",
        database_platform_url="postgresql+asyncpg://rag_platform:pass@prod:5432/rag",
    )
    with pytest.raises(ValueError) as exc:
        settings.validate_production_settings()
    assert "Wildcard '*' CORS origin is forbidden in production" in str(exc.value)
