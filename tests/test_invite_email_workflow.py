from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks, HTTPException
from starlette.requests import Request

from app.api.v1.invites import (
    accept_invite,
    create_invite,
    preview_invite,
    resend_invite,
    revoke_invite,
)
from app.api.v1.platform import invite_tenant_admin, resend_tenant_admin_invite
from app.core.security import hash_token
from app.models.group import Group, GroupMember
from app.models.invite import Invite, InviteEmailStatus, InviteStatus, InviteType
from app.models.tenant import Tenant, TenantMember
from app.models.user import User
from app.schemas.invite import InviteAcceptRequest, InviteCreateRequest
from app.services.email import dispatch_invite_email_task
from app.services.email_provider import SMTPProvider


@pytest.fixture(scope="session", autouse=True)
def create_tables():
    """Override conftest.create_tables for unit tests without external DB."""
    yield


def _make_async_cm(db_mock):
    cm = AsyncMock()
    cm.__aenter__.return_value = db_mock
    cm.__aexit__.return_value = None
    tx = AsyncMock()
    tx.__aenter__.return_value = None
    tx.__aexit__.return_value = None
    db_mock.begin = MagicMock(return_value=tx)
    return cm


@pytest.mark.asyncio
async def test_smtp_provider_explicit_starttls_and_implicit_tls_and_timeout():
    with patch("app.services.email_provider.aiosmtplib.send", AsyncMock()) as mock_send:
        provider = SMTPProvider()
        provider.host = "smtp.example.com"
        provider.port = 587
        provider.username = "u"
        provider.password = "p"
        provider.use_tls = False
        provider.start_tls = True
        provider.timeout = 7.5
        provider.from_email = "noreply@example.com"

        await provider.send("to@example.com", "Subj", "<p>Hi</p>", "Hi")
        kwargs = mock_send.await_args.kwargs
        assert kwargs["use_tls"] is False
        assert kwargs["start_tls"] is True
        assert kwargs["timeout"] == 7.5

        provider.port = 465
        provider.use_tls = True
        provider.start_tls = False
        await provider.send("to@example.com", "Subj", "<p>Hi</p>", "Hi")
        kwargs2 = mock_send.await_args.kwargs
        assert kwargs2["use_tls"] is True
        assert kwargs2["start_tls"] is False


@pytest.mark.asyncio
async def test_dispatch_email_smtp_failure_and_timeout_updates_status_without_token_leak():
    tenant_id = uuid4()
    invite_id = uuid4()
    actor_id = uuid4()
    raw_token = "SUPER_SECRET_RAW_TOKEN_12345"
    invite_url = f"http://localhost:8501/auth/invites/{raw_token}"

    invite = MagicMock(spec=Invite)
    invite.id = invite_id
    invite.tenant_id = tenant_id
    invite.email_attempts = 0
    invite.email_status = InviteEmailStatus.pending.value
    invite.email_last_error = None
    invite.email_sent_at = None

    mock_db = AsyncMock()
    mock_db.get = AsyncMock(return_value=invite)

    failing_provider = MagicMock()
    failing_provider.send = AsyncMock(
        side_effect=asyncio.TimeoutError(f"SMTP timed out for {invite_url}")
    )

    with (
        patch("app.services.email_provider.get_email_provider", return_value=failing_provider),
        patch("app.db.session.async_session_factory", return_value=_make_async_cm(mock_db)),
        patch("app.db.session.set_tenant_context", AsyncMock()),
        patch("app.services.audit.log_audit_event", AsyncMock()) as mock_audit,
    ):
        delivered = await dispatch_invite_email_task(
            invite_id=invite_id,
            tenant_id=tenant_id,
            to="user@example.com",
            tenant_name="Acme",
            invite_url=invite_url,
            role="member",
            expires_at="2026-12-01T00:00:00Z",
            actor_id=actor_id,
            max_attempts=3,
            retry_delay_seconds=0,
        )

    assert delivered is False
    assert invite.email_status == InviteEmailStatus.failed.value
    assert invite.email_attempts == 3
    assert raw_token not in invite.email_last_error
    assert "[REDACTED_URL]" in invite.email_last_error
    assert mock_audit.await_args.kwargs["event_type"] == "invite.email_failed"
    assert raw_token not in str(mock_audit.await_args.kwargs["metadata"])


@pytest.mark.asyncio
async def test_dispatch_email_success_sets_sent_status_and_audits():
    tenant_id = uuid4()
    invite_id = uuid4()
    invite = MagicMock(spec=Invite)
    invite.id = invite_id
    invite.email_attempts = 0

    mock_db = AsyncMock()
    mock_db.get = AsyncMock(return_value=invite)
    ok_provider = MagicMock()
    ok_provider.send = AsyncMock()

    with (
        patch("app.services.email_provider.get_email_provider", return_value=ok_provider),
        patch("app.db.session.async_session_factory", return_value=_make_async_cm(mock_db)),
        patch("app.db.session.set_tenant_context", AsyncMock()),
        patch("app.services.audit.log_audit_event", AsyncMock()) as mock_audit,
    ):
        delivered = await dispatch_invite_email_task(
            invite_id=invite_id,
            tenant_id=tenant_id,
            to="user@example.com",
            tenant_name="Acme <Corp>",
            invite_url="http://localhost:8501/auth/invites/tok",
            role="member",
            expires_at="2026-12-01T00:00:00Z",
            max_attempts=3,
            retry_delay_seconds=0,
        )

    assert delivered is True
    assert invite.email_status == InviteEmailStatus.sent.value
    assert invite.email_attempts == 1
    assert invite.email_sent_at is not None
    assert mock_audit.await_args.kwargs["event_type"] == "invite.email_sent"
    # HTML escaping check
    sent_html = ok_provider.send.await_args.args[2]
    assert "Acme &lt;Corp&gt;" in sent_html


@pytest.mark.asyncio
async def test_unauthorized_and_cross_tenant_group_invite_creation():
    tenant_a = uuid4()
    tenant_b = uuid4()
    user_id = uuid4()
    bg = BackgroundTasks()
    mock_db = AsyncMock()

    # Member rejected (403)
    try:
        await create_invite(
            tenant_id=tenant_a,
            request=InviteCreateRequest(email="x@example.com", role="member"),
            background_tasks=bg,
            current_user={"sub": str(user_id), "tenant_id": str(tenant_a), "roles": ["member"], "membership_status": "active"},
            db=mock_db,
        )
        assert False, "Expected 403 for member"
    except HTTPException as exc:
        assert exc.status_code == 403

    # Cross-tenant group rejected (404)
    admin_user = {"sub": str(user_id), "tenant_id": str(tenant_a), "roles": ["admin"], "membership_status": "active"}
    mock_tenant = MagicMock(spec=Tenant, id=tenant_a, name="Tenant A")
    cross_group = MagicMock(spec=Group, id=uuid4(), tenant_id=tenant_b, deleted_at=None)
    mock_db.get = AsyncMock(return_value=cross_group)

    with patch("app.api.v1.invites.TenantRepository") as MockTR:
        MockTR.return_value.get_by_id = AsyncMock(return_value=mock_tenant)
        try:
            await create_invite(
                tenant_id=tenant_a,
                request=InviteCreateRequest(email="x@example.com", role="member", group_id=str(cross_group.id)),
                background_tasks=bg,
                current_user=admin_user,
                db=mock_db,
            )
            assert False, "Expected 404 for cross-tenant group"
        except HTTPException as exc:
            assert exc.status_code == 404


@pytest.mark.asyncio
async def test_resend_rotates_token_hash_and_logs_audit():
    tenant_id = uuid4()
    invite_id = uuid4()
    admin_id = uuid4()
    old_hash = hash_token("old-raw-token")

    invite = Invite(
        id=invite_id,
        tenant_id=tenant_id,
        email="user@example.com",
        role="member",
        token_hash=old_hash,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
        max_uses=1,
        used_count=0,
        status=InviteStatus.pending.value,
        invite_type=InviteType.member,
        created_by=admin_id,
        created_at=datetime.now(timezone.utc),
        email_status=InviteEmailStatus.failed.value,
    )
    mock_tenant = MagicMock(spec=Tenant, id=tenant_id, name="Acme")
    mock_db = AsyncMock()
    bg = BackgroundTasks()
    admin_user = {"sub": str(admin_id), "tenant_id": str(tenant_id), "roles": ["admin"], "membership_status": "active"}

    with (
        patch("app.api.v1.invites.InviteRepository") as MockIR,
        patch("app.api.v1.invites.TenantRepository") as MockTR,
        patch("app.api.v1.invites.log_audit_event", AsyncMock()) as mock_audit,
    ):
        MockIR.return_value.get_by_id = AsyncMock(return_value=invite)
        MockTR.return_value.get_by_id = AsyncMock(return_value=mock_tenant)

        resp = await resend_invite(
            tenant_id=tenant_id,
            invite_id=invite_id,
            background_tasks=bg,
            current_user=admin_user,
            db=mock_db,
        )

    assert invite.token_hash != old_hash
    assert resp.email_status == InviteEmailStatus.pending.value
    assert len(bg.tasks) == 1
    assert mock_audit.await_args.kwargs["event_type"] == "invite.resent"
    assert "token" not in str(mock_audit.await_args.kwargs.get("metadata", {}))


@pytest.mark.asyncio
async def test_token_tampering_expired_revoked_and_email_mismatch():
    tenant_id = uuid4()
    mock_db = AsyncMock()
    req = MagicMock(spec=Request)

    # 1. Tampered / unknown token -> 404
    with patch("app.api.v1.invites.InviteRepository") as MockIR:
        MockIR.return_value.get_by_token_hash = AsyncMock(return_value=None)
        try:
            await accept_invite(
                request=req,
                accept_request=InviteAcceptRequest(token="tampered", password="Password123!", full_name="Test"),
                db=mock_db,
            )
            assert False, "Expected 404"
        except HTTPException as exc:
            assert exc.status_code == 404

    # 2. Expired invite -> 410 + status=expired + invite.expired audit
    expired_invite = Invite(
        id=uuid4(),
        tenant_id=tenant_id,
        email="u@example.com",
        role="member",
        token_hash=hash_token("exp-tok"),
        expires_at=datetime.now(timezone.utc) - timedelta(minutes=5),
        max_uses=1,
        used_count=0,
        status=InviteStatus.pending.value,
        invite_type=InviteType.member,
        created_by=uuid4(),
    )
    with (
        patch("app.api.v1.invites.InviteRepository") as MockIR,
        patch("app.api.v1.invites.log_audit_event", AsyncMock()) as mock_audit,
    ):
        MockIR.return_value.get_by_token_hash = AsyncMock(return_value=expired_invite)
        try:
            await accept_invite(
                request=req,
                accept_request=InviteAcceptRequest(token="exp-tok", password="Password123!", full_name="Test"),
                db=mock_db,
            )
            assert False, "Expected 410 for expired"
        except HTTPException as exc:
            assert exc.status_code == 410
            assert expired_invite.status == InviteStatus.expired.value
            assert mock_audit.await_args.kwargs["event_type"] == "invite.expired"

    # 3. Email binding mismatch -> 403
    bound_invite = Invite(
        id=uuid4(),
        tenant_id=tenant_id,
        email="alice@example.com",
        role="member",
        token_hash=hash_token("bound-tok"),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        max_uses=1,
        used_count=0,
        status=InviteStatus.pending.value,
        invite_type=InviteType.member,
        created_by=uuid4(),
    )
    with patch("app.api.v1.invites.InviteRepository") as MockIR:
        MockIR.return_value.get_by_token_hash = AsyncMock(return_value=bound_invite)
        try:
            await accept_invite(
                request=req,
                accept_request=InviteAcceptRequest(
                    token="bound-tok",
                    password="Password123!",
                    full_name="Mallory",
                    email="mallory@example.com",
                ),
                db=mock_db,
            )
            assert False, "Expected 403 for email mismatch"
        except HTTPException as exc:
            assert exc.status_code == 403


@pytest.mark.asyncio
async def test_atomic_acceptance_group_dedup_and_duplicate_rejection():
    tenant_id = uuid4()
    group_id = uuid4()
    user_id = uuid4()
    raw_token = "valid-accept-token"

    invite = Invite(
        id=uuid4(),
        tenant_id=tenant_id,
        email="dev@example.com",
        role="member",
        group_id=group_id,
        token_hash=hash_token(raw_token),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=2),
        max_uses=1,
        used_count=0,
        status=InviteStatus.pending.value,
        invite_type=InviteType.member,
        created_by=uuid4(),
    )

    mock_user = MagicMock(spec=User, id=user_id, email="dev@example.com", password_hash="hashed", full_name="Dev")
    mock_group = MagicMock(spec=Group, id=group_id, tenant_id=tenant_id, deleted_at=None)
    mock_identity = MagicMock(
        user_id=user_id,
        tenant_id=tenant_id,
        roles=["member"],
        groups=["Developers"],
        clearance=1,
        membership_status="active",
        acl_version=1,
        permission_version=1,
    )

    mock_db = AsyncMock()
    mock_db.get = AsyncMock(return_value=mock_group)
    mock_db.add = MagicMock()
    gm_res = MagicMock()
    gm_res.scalar_one_or_none.return_value = None
    mock_db.execute = AsyncMock(return_value=gm_res)

    req = MagicMock(spec=Request)

    async def fake_consume(inv):
        inv.used_count += 1
        if inv.used_count >= inv.max_uses:
            inv.status = InviteStatus.accepted.value
        return inv

    with (
        patch("app.api.v1.invites.InviteRepository") as MockIR,
        patch("app.repositories.user.UserRepository") as MockUR,
        patch("app.repositories.user.TenantMemberRepository") as MockMR,
        patch("app.repositories.user.RefreshTokenRepository") as MockRR,
        patch("app.services.identity.resolve_identity", AsyncMock(return_value=mock_identity)),
        patch("app.api.v1.invites.audit_log", AsyncMock()) as mock_audit,
    ):
        MockIR.return_value.get_by_token_hash = AsyncMock(return_value=invite)
        MockIR.return_value.consume_use = AsyncMock(side_effect=fake_consume)
        MockUR.return_value.get_by_email = AsyncMock(return_value=mock_user)
        MockMR.return_value.get_by_user_tenant = AsyncMock(return_value=None)
        MockMR.return_value.create = AsyncMock()
        MockRR.return_value.create = AsyncMock()

        res = await accept_invite(
            request=req,
            accept_request=InviteAcceptRequest(
                token=raw_token,
                password="Password123!",
                full_name="Dev",
                email="dev@example.com",
            ),
            db=mock_db,
        )

        # Verify FOR UPDATE was requested
        MockIR.return_value.get_by_token_hash.assert_awaited_with(hash_token(raw_token), for_update=True)
        assert "access_token" in res
        assert invite.status == InviteStatus.accepted.value
        # GroupMember added atomically
        assert any(isinstance(call.args[0], GroupMember) for call in mock_db.add.call_args_list)
        assert raw_token not in str(mock_audit.await_args.kwargs["metadata"])

        # Second / duplicate acceptance rejected with 410
        try:
            await accept_invite(
                request=req,
                accept_request=InviteAcceptRequest(
                    token=raw_token,
                    password="Password123!",
                    full_name="Dev",
                    email="dev@example.com",
                ),
                db=mock_db,
            )
            assert False, "Expected 410 on duplicate acceptance"
        except HTTPException as exc:
            assert exc.status_code == 410
