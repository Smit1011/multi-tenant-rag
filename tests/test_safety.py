from __future__ import annotations

import pytest
from app.db.safety import validate_app_database_role


def test_valid_app_database_role():
    # rag_app is allowed
    validate_app_database_role("postgresql+asyncpg://rag_app:pass@localhost:5432/multi_tenant_rag")
    # rag_test is allowed
    validate_app_database_role("postgresql+asyncpg://rag_test:pass@localhost:5432/multi_tenant_rag_test")


def test_disallowed_app_database_roles():
    for role in ["postgres", "rag_migrate", "rag_platform"]:
        with pytest.raises(RuntimeError) as exc_info:
            validate_app_database_role(f"postgresql+asyncpg://{role}:pass@localhost:5432/multi_tenant_rag")
        assert f"Security violation: normal application engine cannot connect as privileged role '{role}'" in str(exc_info.value)
