from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from starlette.requests import Request

from app.api.v1.auth import SYSTEM_TENANT_ID, change_password, confirm_password_reset, login, logout, refresh
from app.core.security import create_refresh_token, decode_token, hash_password, hash_token
from app.models.tenant import MemberStatus
from app.models.user import PasswordResetToken, User
from app.services.identity import IdentityContext
from fastapi import HTTPException
from app.schemas.auth import ChangePasswordRequest, LoginRequest, PasswordResetConfirmRequest


@pytest.fixture(scope="session", autouse=True)
def create_tables():
    """Override conftest.create_tables to avoid network DB connection for unit tests."""
    yield


@pytest.mark.asyncio
async def test_superadmin_login_family_id_matches_db():
    user_id = uuid4()
    mock_user = MagicMock(spec=User)
    mock_user.id = user_id
    mock_user.email = "superadmin@example.com"
    mock_user.password_hash = "hashed_pw"
    mock_user.is_active = True
    mock_user.is_superadmin = True
    mock_user.deleted_at = None

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)

    login_req = LoginRequest(
        email="superadmin@example.com",
        password="ValidPassword123",
    )

    mock_request = MagicMock(spec=Request)
    mock_request.client.host = "127.0.0.1"
    mock_request.headers = {}
    mock_response = MagicMock()

    created_refresh_record = {}

    async def mock_refresh_create(u_id, t_id, t_hash, f_id, exp_at):
        created_refresh_record["user_id"] = u_id
        created_refresh_record["tenant_id"] = t_id
        created_refresh_record["token_hash"] = t_hash
        created_refresh_record["family_id"] = f_id
        created_refresh_record["expires_at"] = exp_at

    with patch("app.repositories.user.UserRepository.get_by_email", return_value=mock_user):
        with patch("app.api.v1.auth.verify_password", return_value=True):
            with patch("app.repositories.user.RefreshTokenRepository.create", side_effect=mock_refresh_create):
                with patch("app.api.v1.auth.audit_log", new_callable=AsyncMock):
                    resp = await login(
                        request=mock_request,
                        login_request=login_req,
                        response=mock_response,
                        db=mock_db,
                    )

    assert resp.access_token is not None
    assert resp.refresh_token is not None

    # Decode refresh token
    payload = decode_token(resp.refresh_token)
    assert payload is not None
    assert payload["type"] == "refresh"
    assert payload["sub"] == str(user_id)
    assert payload["tenant_id"] == str(SYSTEM_TENANT_ID)

    # CRITICAL: Verify family_id in JWT payload exactly matches DB record
    token_family_id = payload["family_id"]
    db_family_id = str(created_refresh_record["family_id"])
    assert token_family_id == db_family_id, (
        f"Family ID mismatch! JWT has {token_family_id} but DB has {db_family_id}"
    )

    # Verify token hash
    assert created_refresh_record["token_hash"] == hash_token(resp.refresh_token)


@pytest.mark.asyncio
async def test_refresh_preserves_family_id_for_regular_user():
    from app.api.v1.auth import refresh
    from app.core.security import create_refresh_token
    from app.models.tenant import MemberStatus
    from app.services.identity import IdentityContext

    user_id = uuid4()
    tenant_id = uuid4()
    family_id = uuid4()

    # Create old refresh token with family_id
    old_token_str, _ = create_refresh_token(
        user_id=str(user_id),
        tenant_id=str(tenant_id),
        family_id=str(family_id),
    )

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)

    mock_stored_token = MagicMock()
    mock_stored_token.family_id = family_id
    mock_stored_token.rotated_at = None
    mock_stored_token.revoked_at = None

    mock_user = MagicMock(spec=User)
    mock_user.id = user_id
    mock_user.is_active = True
    mock_user.deleted_at = None
    mock_user.is_superadmin = False

    mock_member = MagicMock()
    mock_member.status = MemberStatus.active

    mock_identity = IdentityContext(
        user_id=user_id,
        tenant_id=tenant_id,
        tenant_slug="acme",
        tenant_name="Acme Corp",
        email="user@example.com",
        full_name="Regular User",
        roles=["member"],
        groups=[],
        clearance=1,
        membership_status="active",
        acl_version=1,
        permission_version=1,
        is_active=True,
    )

    created_records = []

    async def mock_refresh_create(u_id, t_id, t_hash, f_id, exp_at):
        created_records.append({
            "user_id": u_id,
            "tenant_id": t_id,
            "token_hash": t_hash,
            "family_id": f_id,
        })

    with patch("app.repositories.user.RefreshTokenRepository.get_by_hash", return_value=mock_stored_token):
        with patch("app.repositories.user.UserRepository.get_by_id", return_value=mock_user):
            with patch("app.repositories.user.TenantMemberRepository.get_by_user_tenant", return_value=mock_member):
                with patch("app.api.v1.auth.resolve_identity", return_value=mock_identity):
                    with patch("app.repositories.user.RefreshTokenRepository.create", side_effect=mock_refresh_create):
                        with patch("app.api.v1.auth.audit_log", new_callable=AsyncMock):
                            resp = await refresh(
                                request={"refresh_token": old_token_str},
                                db=mock_db,
                            )

    assert resp.access_token is not None
    assert resp.refresh_token is not None

    # CRITICAL: Verify new token has the SAME family_id
    new_payload = decode_token(resp.refresh_token)
    assert new_payload is not None
    assert new_payload["family_id"] == str(family_id)

    # Verify database record has the SAME family_id
    assert len(created_records) == 1
    assert created_records[0]["family_id"] == family_id

    # Verify old token was marked rotated and revoked
    assert mock_stored_token.rotated_at is not None
    assert mock_stored_token.revoked_at is not None


@pytest.mark.asyncio
async def test_refresh_preserves_family_id_for_superadmin():
    from app.api.v1.auth import refresh
    from app.core.security import create_refresh_token

    user_id = uuid4()
    family_id = uuid4()

    old_token_str, _ = create_refresh_token(
        user_id=str(user_id),
        tenant_id=str(SYSTEM_TENANT_ID),
        family_id=str(family_id),
    )

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)

    mock_stored_token = MagicMock()
    mock_stored_token.family_id = family_id
    mock_stored_token.rotated_at = None
    mock_stored_token.revoked_at = None

    mock_user = MagicMock(spec=User)
    mock_user.id = user_id
    mock_user.is_active = True
    mock_user.deleted_at = None
    mock_user.is_superadmin = True

    created_records = []

    async def mock_refresh_create(u_id, t_id, t_hash, f_id, exp_at):
        created_records.append({
            "user_id": u_id,
            "tenant_id": t_id,
            "token_hash": t_hash,
            "family_id": f_id,
        })

    with patch("app.repositories.user.RefreshTokenRepository.get_by_hash", return_value=mock_stored_token):
        with patch("app.repositories.user.UserRepository.get_by_id", return_value=mock_user):
            with patch("app.repositories.user.RefreshTokenRepository.create", side_effect=mock_refresh_create):
                with patch("app.api.v1.auth.audit_log", new_callable=AsyncMock):
                    resp = await refresh(
                        request={"refresh_token": old_token_str},
                        db=mock_db,
                    )

    assert resp.access_token is not None
    assert resp.refresh_token is not None

    new_payload = decode_token(resp.refresh_token)
    assert new_payload is not None
    assert new_payload["family_id"] == str(family_id)
    assert new_payload["tenant_id"] == str(SYSTEM_TENANT_ID)

    assert len(created_records) == 1
    assert created_records[0]["family_id"] == family_id
    assert created_records[0]["tenant_id"] == SYSTEM_TENANT_ID


@pytest.mark.asyncio
async def test_token_reuse_detected_revokes_entire_family():
    from app.api.v1.auth import refresh
    from app.core.security import create_refresh_token
    from fastapi import HTTPException

    user_id = uuid4()
    tenant_id = uuid4()
    family_id = uuid4()

    # Old token that has already been rotated/revoked
    replayed_token_str, _ = create_refresh_token(
        user_id=str(user_id),
        tenant_id=str(tenant_id),
        family_id=str(family_id),
    )

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)
    mock_db.in_transaction = MagicMock(return_value=True)

    # In DB: Token 1 was revoked
    mock_revoked_token = MagicMock()
    mock_revoked_token.family_id = family_id
    mock_revoked_token.revoked_at = datetime.now(timezone.utc)

    # Active token in DB for the same family (e.g. Token 2)
    mock_active_token = MagicMock()
    mock_active_token.family_id = family_id
    mock_active_token.revoked_at = None

    tokens_in_family = [mock_revoked_token, mock_active_token]

    async def mock_revoke_family(f_id):
        for t in tokens_in_family:
            if t.family_id == f_id and t.revoked_at is None:
                t.revoked_at = datetime.now(timezone.utc)
        return 1

    with patch("app.repositories.user.RefreshTokenRepository.get_by_hash", return_value=None):
        with patch("app.repositories.user.RefreshTokenRepository.get_by_hash_any_status", return_value=mock_revoked_token):
            with patch("app.repositories.user.RefreshTokenRepository.get_revoked_by_family", return_value=mock_revoked_token):
                with patch("app.repositories.user.RefreshTokenRepository.revoke_family", side_effect=mock_revoke_family) as mock_revoke:
                    with patch("app.api.v1.auth.audit_log", new_callable=AsyncMock) as mock_audit:
                        with pytest.raises(HTTPException) as exc_info:
                            await refresh(
                                request={"refresh_token": replayed_token_str},
                                db=mock_db,
                            )
                        assert exc_info.value.status_code == 401
                        assert "Token reuse detected, family revoked" in exc_info.value.detail

    # CRITICAL: Verify revoke_family was called with family_id
    mock_revoke.assert_awaited_once_with(family_id)

    # CRITICAL: Verify the active token in the family was revoked!
    assert mock_active_token.revoked_at is not None

    # CRITICAL: Verify audit log recorded reuse
    mock_audit.assert_awaited_once()
    assert mock_audit.call_args[1]["event_type"] == "token.reuse_detected"
    assert mock_audit.call_args[1]["metadata"]["family_id"] == str(family_id)


@pytest.mark.asyncio
async def test_unknown_token_without_family_fails_without_reuse():
    from app.api.v1.auth import refresh
    from app.core.security import create_refresh_token
    from fastapi import HTTPException

    user_id = uuid4()
    tenant_id = uuid4()
    family_id = uuid4()

    fake_token_str, _ = create_refresh_token(
        user_id=str(user_id),
        tenant_id=str(tenant_id),
        family_id=str(family_id),
    )

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)

    with patch("app.repositories.user.RefreshTokenRepository.get_by_hash", return_value=None):
        with patch("app.repositories.user.RefreshTokenRepository.get_by_hash_any_status", return_value=None):
            with patch("app.repositories.user.RefreshTokenRepository.get_revoked_by_family", return_value=None):
                with patch("app.repositories.user.RefreshTokenRepository.revoke_family", new_callable=AsyncMock) as mock_revoke:
                    with pytest.raises(HTTPException) as exc_info:
                        await refresh(
                            request={"refresh_token": fake_token_str},
                            db=mock_db,
                        )
                    assert exc_info.value.status_code == 401
                    assert "Refresh token not found or revoked" in exc_info.value.detail

    mock_revoke.assert_not_awaited()


@pytest.mark.asyncio
async def test_refresh_repo_get_by_hash_for_update_applies_row_lock():
    from app.repositories.user import RefreshTokenRepository

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = None
    mock_db.execute.return_value = mock_result
    repo = RefreshTokenRepository(mock_db)

    await repo.get_by_hash("sample_hash", for_update=True)

    mock_db.execute.assert_awaited_once()
    called_stmt = mock_db.execute.call_args[0][0]
    # Verify FOR UPDATE clause is present in compiled SQL
    compiled_sql = str(called_stmt.compile(compile_kwargs={"literal_binds": True}))
    assert "FOR UPDATE" in compiled_sql


@pytest.mark.asyncio
async def test_refresh_uses_for_update_and_commits_atomically():
    from app.api.v1.auth import refresh
    from app.core.security import create_refresh_token
    from app.models.tenant import MemberStatus
    from app.services.identity import IdentityContext

    user_id = uuid4()
    tenant_id = uuid4()
    family_id = uuid4()

    token_str, _ = create_refresh_token(
        user_id=str(user_id),
        tenant_id=str(tenant_id),
        family_id=str(family_id),
    )

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)
    # Track transaction state realistically
    in_tx = False

    def check_in_tx():
        return in_tx

    async def do_begin():
        nonlocal in_tx
        in_tx = True

    async def do_commit():
        nonlocal in_tx
        in_tx = False

    mock_db.in_transaction = MagicMock(side_effect=check_in_tx)
    mock_db.begin = AsyncMock(side_effect=do_begin)
    mock_db.commit = AsyncMock(side_effect=do_commit)

    mock_stored_token = MagicMock()
    mock_stored_token.family_id = family_id
    mock_stored_token.rotated_at = None
    mock_stored_token.revoked_at = None

    mock_user = MagicMock(spec=User)
    mock_user.id = user_id
    mock_user.is_active = True
    mock_user.deleted_at = None
    mock_user.is_superadmin = False

    mock_member = MagicMock()
    mock_member.status = MemberStatus.active

    mock_identity = IdentityContext(
        user_id=user_id,
        tenant_id=tenant_id,
        tenant_slug="acme",
        tenant_name="Acme Corp",
        email="user@example.com",
        full_name="Regular User",
        roles=["member"],
        groups=[],
        clearance=1,
        membership_status="active",
        acl_version=1,
        permission_version=1,
        is_active=True,
    )

    with patch("app.repositories.user.RefreshTokenRepository.get_by_hash", return_value=mock_stored_token) as mock_get_hash:
        with patch("app.repositories.user.UserRepository.get_by_id", return_value=mock_user):
            with patch("app.repositories.user.TenantMemberRepository.get_by_user_tenant", return_value=mock_member):
                with patch("app.api.v1.auth.resolve_identity", return_value=mock_identity):
                    with patch("app.repositories.user.RefreshTokenRepository.create", new_callable=AsyncMock):
                        with patch("app.api.v1.auth.audit_log", new_callable=AsyncMock):
                            resp = await refresh(
                                request={"refresh_token": token_str},
                                db=mock_db,
                            )

    assert resp.access_token is not None
    # CRITICAL: Verify get_by_hash was called with for_update=True
    mock_get_hash.assert_awaited_once()
    assert mock_get_hash.call_args[1].get("for_update") is True or (
        len(mock_get_hash.call_args[0]) > 1 and mock_get_hash.call_args[0][1] is True
    )

    # CRITICAL: Verify transaction was begun and committed
    mock_db.begin.assert_awaited_once()
    mock_db.commit.assert_awaited()


@pytest.mark.asyncio
async def test_refresh_sets_tenant_context_before_lookup():
    """Issue 43 (D-5): Verify set_tenant_context is called with tenant_id from token payload before querying refresh_tokens."""
    user_id = uuid4()
    tenant_id = uuid4()
    family_id = uuid4()

    token_str, _ = create_refresh_token(
        user_id=str(user_id),
        tenant_id=str(tenant_id),
        family_id=str(family_id),
    )

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)

    mock_stored_token = MagicMock()
    mock_stored_token.family_id = family_id
    mock_stored_token.rotated_at = None
    mock_stored_token.revoked_at = None

    mock_user = MagicMock(spec=User)
    mock_user.id = user_id
    mock_user.is_active = True
    mock_user.deleted_at = None
    mock_user.is_superadmin = False

    mock_member = MagicMock()
    mock_member.status = MemberStatus.active

    mock_identity = IdentityContext(
        user_id=user_id,
        tenant_id=tenant_id,
        tenant_slug="acme",
        tenant_name="Acme Corp",
        email="user@example.com",
        full_name="Regular User",
        roles=["member"],
        groups=[],
        clearance=1,
        membership_status="active",
        acl_version=1,
        permission_version=1,
        is_active=True,
    )

    call_order = []

    async def tracking_set_context(session, t_id):
        call_order.append(("set_tenant_context", t_id))

    async def tracking_get_hash(t_hash, for_update=False):
        call_order.append(("get_by_hash", t_hash))
        return mock_stored_token

    with patch("app.db.session.set_tenant_context", side_effect=tracking_set_context) as mock_set_context:
        with patch("app.repositories.user.RefreshTokenRepository.get_by_hash", side_effect=tracking_get_hash):
            with patch("app.repositories.user.UserRepository.get_by_id", return_value=mock_user):
                with patch("app.repositories.user.TenantMemberRepository.get_by_user_tenant", return_value=mock_member):
                    with patch("app.api.v1.auth.resolve_identity", return_value=mock_identity):
                        with patch("app.repositories.user.RefreshTokenRepository.create", new_callable=AsyncMock):
                            with patch("app.api.v1.auth.audit_log", new_callable=AsyncMock):
                                resp = await refresh(
                                    request={"refresh_token": token_str},
                                    db=mock_db,
                                )

    assert resp.access_token is not None
    mock_set_context.assert_awaited_once_with(mock_db, tenant_id)
    # Ensure set_tenant_context was called BEFORE get_by_hash
    assert len(call_order) >= 2
    assert call_order[0][0] == "set_tenant_context"
    assert call_order[0][1] == tenant_id
    assert call_order[1][0] == "get_by_hash"


@pytest.mark.asyncio
async def test_refresh_invalid_tenant_claim_rejects():
    """Issue 43 (D-5): Verify refresh rejects immediately with 401 if tenant_id claim is malformed."""
    user_id = uuid4()
    # Create token with invalid tenant_id
    token_str, _ = create_refresh_token(
        user_id=str(user_id),
        tenant_id="not-a-valid-uuid",
        family_id=str(uuid4()),
    )

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)

    with pytest.raises(HTTPException) as exc_info:
        await refresh(
            request={"refresh_token": token_str},
            db=mock_db,
        )

    assert exc_info.value.status_code == 401
    assert "Invalid tenant claim" in exc_info.value.detail


@pytest.mark.asyncio
async def test_logout_sets_tenant_context_and_revokes():
    """Issue 44 (D-6): Verify logout sets tenant context for RLS before revoking token."""
    user_id = uuid4()
    tenant_id = uuid4()
    family_id = uuid4()

    token_str, _ = create_refresh_token(
        user_id=str(user_id),
        tenant_id=str(tenant_id),
        family_id=str(family_id),
    )

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)

    mock_stored_token = MagicMock()
    mock_stored_token.family_id = family_id
    mock_stored_token.revoked_at = None

    call_order = []

    async def tracking_set_context(session, t_id):
        call_order.append(("set_tenant_context", t_id))

    async def tracking_get_hash(t_hash, for_update=False):
        call_order.append(("get_by_hash", t_hash))
        return mock_stored_token

    mock_request = MagicMock()
    mock_request.state = MagicMock()
    mock_request.state.request_id = uuid4()
    mock_request.client = MagicMock()
    mock_request.client.host = "127.0.0.1"

    with patch("app.db.session.set_tenant_context", side_effect=tracking_set_context) as mock_set_context:
        with patch("app.repositories.user.RefreshTokenRepository.get_by_hash", side_effect=tracking_get_hash):
            with patch("app.repositories.user.RefreshTokenRepository.revoke_family", new_callable=AsyncMock) as mock_revoke_family:
                with patch("app.api.v1.auth.audit_log", new_callable=AsyncMock) as mock_audit:
                    resp = await logout(
                        request={"refresh_token": token_str},
                        request_obj=mock_request,
                        db=mock_db,
                    )

    assert resp == {"detail": "Logged out"}
    mock_set_context.assert_awaited_once_with(mock_db, tenant_id)
    mock_revoke_family.assert_awaited_once_with(family_id)
    mock_audit.assert_awaited_once()

    # Ensure set_tenant_context was called BEFORE get_by_hash
    assert len(call_order) >= 2
    assert call_order[0][0] == "set_tenant_context"
    assert call_order[0][1] == tenant_id
    assert call_order[1][0] == "get_by_hash"


@pytest.mark.asyncio
async def test_logout_all_devices_revokes_all_user_tokens():
    """Issue 45 (D-7): Verify logout with all_devices=True revokes all user tokens across the tenant."""
    user_id = uuid4()
    tenant_id = uuid4()
    family_id = uuid4()

    token_str, _ = create_refresh_token(
        user_id=str(user_id),
        tenant_id=str(tenant_id),
        family_id=str(family_id),
    )

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)

    mock_stored_token = MagicMock()
    mock_stored_token.family_id = family_id
    mock_stored_token.revoked_at = None

    mock_request = MagicMock()
    mock_request.state = MagicMock()
    mock_request.state.request_id = uuid4()
    mock_request.client = MagicMock()
    mock_request.client.host = "127.0.0.1"

    with patch("app.db.session.set_tenant_context", new_callable=AsyncMock) as mock_set_context:
        with patch("app.repositories.user.RefreshTokenRepository.get_by_hash", return_value=mock_stored_token):
            with patch("app.repositories.user.RefreshTokenRepository.revoke_user_tokens", new_callable=AsyncMock) as mock_revoke_user:
                with patch("app.repositories.user.RefreshTokenRepository.revoke_family", new_callable=AsyncMock) as mock_revoke_family:
                    with patch("app.api.v1.auth.audit_log", new_callable=AsyncMock):
                        resp = await logout(
                            request={"refresh_token": token_str, "all_devices": True},
                            request_obj=mock_request,
                            db=mock_db,
                        )

    assert resp == {"detail": "Logged out"}
    mock_set_context.assert_awaited_once_with(mock_db, tenant_id)
    mock_revoke_user.assert_awaited_once_with(user_id)
    mock_revoke_family.assert_not_awaited()


@pytest.mark.asyncio
async def test_confirm_password_reset_revokes_user_sessions():
    """Issue 46 (D-8): Verify confirming password reset revokes all user sessions across tenants."""
    user_id = uuid4()
    raw_token = "valid_reset_token_secret"
    token_hash = hash_token(raw_token)

    mock_db = AsyncMock()
    in_tx = False

    def check_in_tx():
        return in_tx

    async def do_begin():
        nonlocal in_tx
        in_tx = True

    async def do_commit():
        nonlocal in_tx
        in_tx = False

    mock_db.in_transaction = MagicMock(side_effect=check_in_tx)
    mock_db.begin = AsyncMock(side_effect=do_begin)
    mock_db.commit = AsyncMock(side_effect=do_commit)

    mock_reset_token = MagicMock(spec=PasswordResetToken)
    mock_reset_token.user_id = user_id
    mock_reset_token.token_hash = token_hash
    mock_reset_token.expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    mock_reset_token.used_at = None

    mock_user = MagicMock(spec=User)
    mock_user.id = user_id
    mock_user.password_hash = "old_password_hash"

    req = PasswordResetConfirmRequest(
        token=raw_token,
        password="NewSecurePassword123!",
    )

    with patch("app.repositories.user.PasswordResetTokenRepository.get_by_hash", return_value=mock_reset_token):
        with patch("app.repositories.user.UserRepository.get_by_id", return_value=mock_user):
            with patch("app.repositories.user.PasswordResetTokenRepository.mark_used", new_callable=AsyncMock) as mock_mark_used:
                with patch("app.repositories.user.RefreshTokenRepository.revoke_user_tokens", new_callable=AsyncMock) as mock_revoke_user:
                    with patch("app.api.v1.auth.audit_log", new_callable=AsyncMock) as mock_audit:
                        resp = await confirm_password_reset(
                            request=req,
                            db=mock_db,
                        )

    assert resp == {"detail": "Password reset successful"}
    assert mock_user.password_hash != "old_password_hash"
    mock_mark_used.assert_awaited_once_with(mock_reset_token)
    mock_revoke_user.assert_awaited_once_with(user_id)
    mock_audit.assert_awaited_once()
    mock_db.commit.assert_awaited()


@pytest.mark.asyncio
async def test_change_password_revokes_user_sessions():
    """Issue 47 (D-9): Verify password change revokes existing refresh tokens and sessions."""
    user_id = uuid4()
    tenant_id = uuid4()

    mock_db = AsyncMock()
    in_tx = False

    def check_in_tx():
        return in_tx

    async def do_begin():
        nonlocal in_tx
        in_tx = True

    async def do_commit():
        nonlocal in_tx
        in_tx = False

    mock_db.in_transaction = MagicMock(side_effect=check_in_tx)
    mock_db.begin = AsyncMock(side_effect=do_begin)
    mock_db.commit = AsyncMock(side_effect=do_commit)

    current_pw = "OldSecurePassword123!"
    old_hash = hash_password(current_pw)

    mock_user = MagicMock(spec=User)
    mock_user.id = user_id
    mock_user.password_hash = old_hash

    current_user = {
        "sub": str(user_id),
        "tenant_id": str(tenant_id),
    }

    req = ChangePasswordRequest(
        current_password=current_pw,
        new_password="NewSecurePassword456!",
    )

    with patch("app.repositories.user.UserRepository.get_by_id", return_value=mock_user):
        with patch("app.repositories.user.RefreshTokenRepository.revoke_user_tokens", new_callable=AsyncMock) as mock_revoke_user:
            with patch("app.api.v1.auth.audit_log", new_callable=AsyncMock) as mock_audit:
                resp = await change_password(
                    request=req,
                    current_user=current_user,
                    db=mock_db,
                )

    assert resp == {"detail": "Password changed successfully"}
    assert mock_user.password_hash != old_hash
    mock_revoke_user.assert_awaited_once_with(user_id)
    mock_audit.assert_awaited_once()
    mock_db.commit.assert_awaited()


def test_password_reset_routes_disambiguated():
    """Issue 48 (D-10): Verify no duplicate routes exist on /password/reset."""
    from app.main import create_app
    app = create_app()

    password_routes = []
    for r in app.routes:
        if hasattr(r, "original_router"):
            for route in r.original_router.routes:
                if "password" in getattr(route, "path", ""):
                    password_routes.append((route.path, list(route.methods), route.endpoint.__name__))

    # Check for duplicate path + method combinations
    seen = set()
    for path, methods, endpoint in password_routes:
        for m in methods:
            key = (path, m)
            assert key not in seen, f"Duplicate route detected for {key} pointing to {endpoint}"
            seen.add(key)

    # Verify canonical assignments
    endpoints_by_path = {p: ep for p, methods, ep in password_routes if "POST" in methods}
    assert endpoints_by_path["/auth/password/forgot"] == "request_password_reset"
    assert endpoints_by_path["/auth/password/reset"] == "confirm_password_reset"
    assert endpoints_by_path["/auth/password/reset/confirm"] == "confirm_password_reset_alias"
    assert endpoints_by_path["/auth/password/change"] == "change_password"


@pytest.mark.asyncio
async def test_login_sets_tenant_context_before_resolving_identity():
    """Issue 49 (D-11): Verify regular login sets tenant context before calling resolve_identity."""
    user_id = uuid4()
    tenant_id = uuid4()
    password = "UserPassword123!"

    mock_user = MagicMock(spec=User)
    mock_user.id = user_id
    mock_user.email = "member@example.com"
    mock_user.password_hash = hash_password(password)
    mock_user.is_active = True
    mock_user.is_superadmin = False
    mock_user.deleted_at = None

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)

    login_req = LoginRequest(
        email="member@example.com",
        password=password,
        tenant_slug="target-tenant",
    )

    memberships = [
        {
            "tenant_id": str(tenant_id),
            "tenant_name": "Target Tenant",
            "tenant_slug": "target-tenant",
            "role": "member",
            "clearance": 1,
            "status": "active",
            "joined_at": datetime.now(timezone.utc),
        }
    ]

    mock_identity = IdentityContext(
        user_id=user_id,
        tenant_id=tenant_id,
        tenant_slug="target-tenant",
        tenant_name="Target Tenant",
        email="member@example.com",
        full_name="Member User",
        roles=["member"],
        groups=[],
        clearance=1,
        membership_status="active",
        acl_version=1,
        permission_version=1,
        is_active=True,
    )

    call_order = []

    async def tracking_set_context(session, t_id):
        call_order.append(("set_tenant_context", t_id))

    async def tracking_resolve_identity(db, u_id, t_id):
        call_order.append(("resolve_identity", t_id))
        return mock_identity

    mock_request = MagicMock()
    mock_request.state = MagicMock()
    mock_request.state.request_id = uuid4()
    mock_request.client = MagicMock()
    mock_request.client.host = "127.0.0.1"
    mock_response = MagicMock()

    with patch("app.repositories.user.UserRepository.get_by_email", return_value=mock_user):
        with patch("app.api.v1.auth.get_user_tenants", return_value=memberships):
            with patch("app.db.session.set_tenant_context", side_effect=tracking_set_context) as mock_set_context:
                with patch("app.api.v1.auth.resolve_identity", side_effect=tracking_resolve_identity):
                    with patch("app.repositories.user.RefreshTokenRepository.create", new_callable=AsyncMock):
                        with patch("app.api.v1.auth.audit_log", new_callable=AsyncMock):
                            resp = await login(
                                request=mock_request,
                                login_request=login_req,
                                response=mock_response,
                                db=mock_db,
                            )

    assert resp.access_token is not None
    mock_set_context.assert_awaited_once_with(mock_db, tenant_id)
    # Ensure set_tenant_context occurred strictly before resolve_identity
    assert len(call_order) == 2
    assert call_order[0][0] == "set_tenant_context"
    assert call_order[0][1] == tenant_id
    assert call_order[1][0] == "resolve_identity"
    assert call_order[1][1] == tenant_id


def test_token_claims_and_validation_enforcement():
    """Issue 50 (D-12): Validate access and refresh token claims, types, and expiry."""
    from app.core.security import (
        create_access_token,
        create_refresh_token,
        decode_token,
        verify_token_type,
        is_token_expired,
        RefreshTokenPayload,
        TokenPayload,
    )

    user_id = str(uuid4())
    tenant_id = str(uuid4())
    family_id = str(uuid4())

    # 1. Access token generation and claims
    access_tok, access_jti = create_access_token(
        user_id=user_id,
        tenant_id=tenant_id,
        roles=["member"],
        groups=["engineering"],
        clearance=2,
        membership_status="active",
        acl_version=1,
        permission_version=1,
    )
    access_payload = decode_token(access_tok)
    assert access_payload is not None
    assert access_payload["sub"] == user_id
    assert access_payload["tenant_id"] == tenant_id
    assert access_payload["roles"] == ["member"]
    assert access_payload["groups"] == ["engineering"]
    assert access_payload["clearance"] == 2
    assert access_payload["membership_status"] == "active"
    assert access_payload["acl_version"] == 1
    assert access_payload["permission_version"] == 1
    assert access_payload["type"] == "access"
    assert access_payload["jti"] == access_jti
    assert "exp" in access_payload and "iat" in access_payload
    assert verify_token_type(access_payload, "access") is True
    assert verify_token_type(access_payload, "refresh") is False
    assert is_token_expired(access_payload) is False

    # 2. Refresh token generation and claims
    refresh_tok, refresh_jti = create_refresh_token(
        user_id=user_id,
        tenant_id=tenant_id,
        family_id=family_id,
    )
    refresh_payload = decode_token(refresh_tok)
    assert refresh_payload is not None
    assert refresh_payload["sub"] == user_id
    assert refresh_payload["tenant_id"] == tenant_id
    assert refresh_payload["family_id"] == family_id
    assert refresh_payload["type"] == "refresh"
    assert refresh_payload["jti"] == refresh_jti
    assert "exp" in refresh_payload and "iat" in refresh_payload
    assert verify_token_type(refresh_payload, "refresh") is True
    assert verify_token_type(refresh_payload, "access") is False
    assert is_token_expired(refresh_payload) is False

    # 3. Reject tokens missing required claims (e.g. without jti or type)
    import jwt
    from app.core.security import SECRET_KEY, ALGORITHM
    tampered_tok = jwt.encode({"sub": user_id}, SECRET_KEY, algorithm=ALGORITHM)
    assert decode_token(tampered_tok) is None


def test_access_token_15_minute_expiry():
    """Issue 51 (D-13): Enforce 15-minute access-token expiry default."""
    from app.core.config import Settings
    from app.core.security import create_access_token, decode_token

    # 1. Config default verification
    fresh_settings = Settings()
    assert fresh_settings.access_token_expire_minutes == 15

    # 2. Created token expiry timestamp check
    token, _ = create_access_token(
        user_id=str(uuid4()),
        tenant_id=str(uuid4()),
        roles=["member"],
        groups=[],
        clearance=1,
        membership_status="active",
        acl_version=1,
        permission_version=1,
    )
    payload = decode_token(token)
    assert payload is not None
    duration_seconds = payload["exp"] - payload["iat"]
    # 15 minutes = 900 seconds (allowing +/- 2s for clock precision)
    assert 898 <= duration_seconds <= 902












