from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from app.api import deps
from app.services import identity as identity_module
from app.core.security import create_access_token


@pytest.mark.asyncio
async def test_get_current_user_sets_tenant_context_before_resolve_identity():
    user_id = uuid4()
    tenant_id = uuid4()

    token, _ = create_access_token(
        user_id=str(user_id),
        tenant_id=str(tenant_id),
        roles=["member"],
        groups=[],
        clearance=1,
        membership_status="active",
        acl_version=1,
        permission_version=1,
    )

    call_order = []

    async def mock_set_tenant_context(session, t_id):
        call_order.append(("set_tenant_context", t_id))

    async def mock_resolve_identity(db, u_id, t_id):
        call_order.append(("resolve_identity", t_id))
        from app.services.identity import IdentityContext
        return IdentityContext(
            user_id=u_id,
            tenant_id=t_id,
            tenant_slug="test",
            tenant_name="Test",
            email="test@example.com",
            full_name="Test User",
            roles=["member"],
            groups=[],
            clearance=1,
            membership_status="active",
            acl_version=1,
            permission_version=1,
            is_active=True,
        )

    mock_db = AsyncMock()
    mock_db.in_transaction.return_value = True

    with patch.object(deps, "set_tenant_context", mock_set_tenant_context), \
         patch.object(deps, "resolve_identity", mock_resolve_identity):
        user_dict = await deps.get_current_user(
            authorization=f"Bearer {token}",
            db=mock_db,
        )

        assert user_dict["sub"] == str(user_id)
        assert len(call_order) == 2
        assert call_order[0] == ("set_tenant_context", tenant_id)
        assert call_order[1] == ("resolve_identity", tenant_id)


@pytest.mark.asyncio
async def test_resolve_identity_sets_tenant_context_first():
    user_id = uuid4()
    tenant_id = uuid4()

    mock_db = AsyncMock()
    mock_db.in_transaction.return_value = True

    with patch("app.db.session.set_tenant_context", new_callable=AsyncMock) as mock_set_ctx:
        # Mock user return None to stop after user lookup
        mock_db.get.return_value = None

        result = await identity_module.resolve_identity(mock_db, user_id, tenant_id)
        assert result is None
        mock_set_ctx.assert_called_once_with(mock_db, tenant_id)
