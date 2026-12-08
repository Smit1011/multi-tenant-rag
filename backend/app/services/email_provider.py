from __future__ import annotations

import aiosmtplib
from email.message import EmailMessage

from app.core.config import get_settings
from app.services.email import EmailProvider


settings = get_settings()


class SMTPProvider:
    def __init__(self) -> None:
        self.host = settings.smtp_host
        self.port = settings.smtp_port
        self.username = settings.smtp_user
        self.password = settings.smtp_password
        self.use_tls = settings.smtp_use_tls
        self.start_tls = settings.smtp_start_tls
        self.timeout = settings.smtp_timeout_seconds
        self.from_email = settings.smtp_from

    async def send(
        self,
        to: str,
        subject: str,
        html: str,
        text: str,
    ) -> None:
        message = EmailMessage()
        message["From"] = self.from_email
        message["To"] = to
        message["Subject"] = subject
        message.set_content(text)
        message.add_alternative(html, subtype="html")

        await aiosmtplib.send(
            message,
            hostname=self.host,
            port=self.port,
            username=self.username,
            password=self.password,
            use_tls=self.use_tls,
            start_tls=self.start_tls,
            timeout=self.timeout,
        )


class MockEmailProvider:
    """Development provider that logs emails instead of sending."""

    def __init__(self) -> None:
        self.sent_emails: list[dict] = []

    async def send(
        self,
        to: str,
        subject: str,
        html: str,
        text: str,
    ) -> None:
        self.sent_emails.append(
            {
                "to": to,
                "subject": subject,
                "html": html,
                "text": text,
            }
        )
        print(f"[MOCK EMAIL] To: {to}, Subject: {subject}")


def get_email_provider() -> EmailProvider:
    if settings.smtp_host and settings.smtp_user and settings.smtp_password:
        return SMTPProvider()
    return MockEmailProvider()