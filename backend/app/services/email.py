from __future__ import annotations

import asyncio
import html as html_lib
import logging
from datetime import datetime, timezone
from typing import Optional, Protocol
from uuid import UUID, uuid4

logger = logging.getLogger(__name__)


class EmailProvider(Protocol):
    async def send(
        self,
        to: str,
        subject: str,
        html: str,
        text: str,
    ) -> None:
        ...


class EmailService:
    def __init__(self, provider: EmailProvider, from_email: str) -> None:
        self.provider = provider
        self.from_email = from_email

    async def send_invite(
        self,
        to: str,
        tenant_name: str,
        invite_url: str,
        role: str,
        expires_at: str,
    ) -> None:
        safe_tenant = html_lib.escape(tenant_name)
        safe_role = html_lib.escape(role)
        safe_url = html_lib.escape(invite_url, quote=True)
        safe_expires = html_lib.escape(expires_at)

        subject = f"Invitation to join {tenant_name}"
        html = f"""
        <html>
            <body>
                <h2>You've been invited to {safe_tenant}</h2>
                <p>You have been invited as <strong>{safe_role}</strong>.</p>
                <p><a href="{safe_url}">View invitation</a></p>
                <p>This invitation expires on {safe_expires}.</p>
                <p>If you didn't expect this invitation, you can safely ignore this email.</p>
            </body>
        </html>
        """
        text = f"""
You've been invited to {tenant_name}
Role: {role}
View invitation here: {invite_url}
Expires: {expires_at}
"""
        await self.provider.send(to, subject, html, text)

    async def send_password_reset(
        self,
        to: str,
        reset_url: str,
        expires_at: str,
        raw_token: str,
    ) -> None:
        subject = "Password Reset Request"
        html = f"""
        <html>
            <body>
                <h2>Password Reset</h2>
                <p>Your password reset code is:</p>
                <p style="font-family: monospace; font-size: 24px; font-weight: bold; letter-spacing: 4px; background: #f5f5f5; padding: 12px 16px; border-radius: 4px; display: inline-block;">{raw_token}</p>
                <p>Go to <a href="{reset_url}">{reset_url}</a> and enter this code to reset your password.</p>
                <p>This code expires on {expires_at}.</p>
                <p>If you didn't request this, please ignore this email.</p>
            </body>
        </html>
        """
        text = f"""
Password Reset
Your reset code: {raw_token}
Go to: {reset_url}
Expires: {expires_at}
"""
        await self.provider.send(to, subject, html, text)

    async def send_ingestion_complete(
        self,
        to: str,
        batch_id: str,
        ready_count: int,
        failed_count: int,
    ) -> None:
        safe_batch = html_lib.escape(batch_id)
        subject = "Dataset Ingestion Complete"
        html = f"""
        <html>
            <body>
                <h2>Dataset Ingestion Complete</h2>
                <p>Your dataset batch (<code>{safe_batch}</code>) has finished processing and is ready for querying.</p>
                <ul>
                    <li>Ready documents: <strong>{ready_count}</strong></li>
                    <li>Failed documents: <strong>{failed_count}</strong></li>
                </ul>
            </body>
        </html>
        """
        text = (
            f"Dataset Ingestion Complete\n"
            f"Batch: {batch_id}\n"
            f"Ready documents: {ready_count}\n"
            f"Failed documents: {failed_count}\n"
        )
        await self.provider.send(to, subject, html, text)


def _sanitize_email_error(exc: Exception, raw_url: str) -> str:
    """Return bounded error string guaranteed not to leak raw invite tokens."""
    msg = f"{type(exc).__name__}: {exc}".replace(raw_url, "[REDACTED_URL]")
    return msg[:500]


async def dispatch_invite_email_task(
    *,
    invite_id: UUID,
    tenant_id: Optional[UUID],
    to: str,
    tenant_name: str,
    invite_url: str,
    role: str,
    expires_at: str,
    actor_id: Optional[UUID] = None,
    max_attempts: Optional[int] = None,
    retry_delay_seconds: float = 0.5,
) -> bool:
    """Send invite email with bounded retries in an isolated DB session.

    Designed for FastAPI BackgroundTasks in MVP and cleanly swappable for
    a Celery/Redis or transactional outbox worker without changing callers.
    """
    from app.core.config import get_settings
    from app.db.session import (
        async_session_factory,
        get_platform_session_factory,
        set_tenant_context,
    )
    from app.models.invite import Invite, InviteEmailStatus
    from app.services.audit import log_audit_event
    from app.services.email_provider import get_email_provider

    cfg = get_settings()
    attempts_limit = max(1, max_attempts or cfg.email_max_retries)
    email_service = EmailService(get_email_provider(), cfg.smtp_from)

    delivered = False
    attempts = 0
    last_error: Optional[str] = None

    for attempt in range(1, attempts_limit + 1):
        attempts = attempt
        try:
            await email_service.send_invite(
                to=to,
                tenant_name=tenant_name,
                invite_url=invite_url,
                role=role,
                expires_at=expires_at,
            )
            delivered = True
            last_error = None
            break
        except Exception as exc:
            last_error = _sanitize_email_error(exc, invite_url)
            logger.warning(
                "Invite email delivery failed",
                extra={
                    "invite_id": str(invite_id),
                    "tenant_id": str(tenant_id) if tenant_id else None,
                    "attempt": attempt,
                    "max_attempts": attempts_limit,
                    "error": last_error,
                },
            )
            if attempt < attempts_limit and retry_delay_seconds > 0:
                await asyncio.sleep(retry_delay_seconds * attempt)

    # Persist delivery status + audit event in an independent session
    try:
        session_factory = (
            get_platform_session_factory() if tenant_id is None else async_session_factory
        )
        async with session_factory() as db:
            async with db.begin():
                if tenant_id is not None:
                    await set_tenant_context(db, tenant_id)
                invite = await db.get(Invite, invite_id)
                if invite is not None:
                    invite.email_attempts = (invite.email_attempts or 0) + attempts
                    if delivered:
                        invite.email_status = InviteEmailStatus.sent.value
                        invite.email_last_error = None
                        invite.email_sent_at = datetime.now(timezone.utc)
                    else:
                        invite.email_status = InviteEmailStatus.failed.value
                        invite.email_last_error = last_error

                if tenant_id is not None:
                    await log_audit_event(
                        db=db,
                        tenant_id=tenant_id,
                        user_id=actor_id,
                        event_type="invite.email_sent" if delivered else "invite.email_failed",
                        request_id=uuid4(),
                        ip=None,
                        metadata={
                            "invite_id": str(invite_id),
                            "attempts": attempts,
                            "email_status": InviteEmailStatus.sent.value if delivered else InviteEmailStatus.failed.value,
                            **({"error": last_error} if last_error else {}),
                        },
                    )
    except Exception as db_exc:
        logger.exception(
            "Failed to persist invite email delivery status",
            extra={"invite_id": str(invite_id), "error": str(db_exc)},
        )

    return delivered