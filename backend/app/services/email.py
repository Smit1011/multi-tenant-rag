from __future__ import annotations

import abc
from typing import Protocol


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
        subject = f"Invitation to join {tenant_name}"
        html = f"""
        <html>
            <body>
                <h2>You've been invited to {tenant_name}</h2>
                <p>You have been invited as <strong>{role}</strong>.</p>
                <p><a href="{invite_url}">View invitation</a></p>
                <p>This invitation expires on {expires_at}.</p>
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
                <p>Your password reset token is:</p>
                <p style="font-family: monospace; background: #f5f5f5; padding: 10px; border-radius: 4px;">{raw_token}</p>
                <p>Go to <a href="{reset_url}">{reset_url}</a> and paste this token to reset your password.</p>
                <p>This token expires on {expires_at}.</p>
                <p>If you didn't request this, please ignore this email.</p>
            </body>
        </html>
        """
        text = f"""
Password Reset
Your reset token: {raw_token}
Go to: {reset_url}
Expires: {expires_at}
"""
        await self.provider.send(to, subject, html, text)