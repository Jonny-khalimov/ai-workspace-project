"""Sending email (shared core). Two interchangeable senders behind one small interface:

- MailpitSender: plain SMTP to the local Supabase Mailpit. Nothing leaves the machine; the
  mails are visible at http://127.0.0.1:54324. The default for local development.
- ResendSender: the Resend HTTP API, for real delivery (needs an API key and a verified
  sender domain).
- DemoSender: sends nothing. The approved email stays visible in the app (the approval card),
  marked "demo". The production default until a Resend key and domain are set up, so the
  public demo can never mail real people.

Privacy: we never log the body (or attachments), only the recipient count and sizes.
"""

import asyncio
import base64
import logging
import smtplib
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import make_msgid
from typing import Protocol
from uuid import uuid4

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

RESEND_URL = "https://api.resend.com/emails"


@dataclass(frozen=True)
class Attachment:
    filename: str
    content: bytes
    mime_type: str  # e.g. "text/calendar"


@dataclass(frozen=True)
class OutgoingEmail:
    to: list[str]
    subject: str
    body: str  # plain text
    attachments: list[Attachment] = field(default_factory=list)
    reply_to: str | None = None


class EmailError(Exception):
    """Sending failed; the message is safe to show the user."""


class EmailSender(Protocol):
    provider: str

    async def send(self, email: OutgoingEmail) -> str:
        """Send and return the provider's message id."""
        ...


def _log_sent(provider: str, email: OutgoingEmail, message_id: str) -> None:
    logger.info(
        "email_sent provider=%s recipients=%d subject_chars=%d body_chars=%d attachments=%d id=%s",
        provider, len(email.to), len(email.subject), len(email.body), len(email.attachments), message_id,
    )


class MailpitSender:
    provider = "mailpit"

    def __init__(self, host: str, port: int, sender: str, timeout_s: float = 10.0) -> None:
        self.host, self.port, self.sender, self.timeout_s = host, port, sender, timeout_s

    def _build(self, email: OutgoingEmail) -> EmailMessage:
        message = EmailMessage()
        message["From"] = self.sender
        message["To"] = ", ".join(email.to)
        message["Subject"] = email.subject
        message["Message-ID"] = make_msgid(domain="ai-workspace.local")
        if email.reply_to:
            message["Reply-To"] = email.reply_to
        message.set_content(email.body)
        for item in email.attachments:
            main, _, sub = item.mime_type.partition("/")
            message.add_attachment(item.content, maintype=main, subtype=sub or "octet-stream", filename=item.filename)
        return message

    def _send_sync(self, message: EmailMessage) -> None:
        with smtplib.SMTP(self.host, self.port, timeout=self.timeout_s) as smtp:
            smtp.send_message(message)

    async def send(self, email: OutgoingEmail) -> str:
        message = self._build(email)
        try:
            # smtplib is blocking: run it in a worker thread.
            await asyncio.to_thread(self._send_sync, message)
        except (OSError, smtplib.SMTPException) as exc:
            logger.warning("email_failed provider=mailpit error=%s", type(exc).__name__)
            raise EmailError("메일 서버(Mailpit)에 연결할 수 없습니다. `supabase start`가 실행 중인지 확인하세요.") from exc
        message_id = str(message["Message-ID"])
        _log_sent(self.provider, email, message_id)
        return message_id


class ResendSender:
    provider = "resend"

    def __init__(self, api_key: str, sender: str, timeout_s: float = 15.0) -> None:
        self._api_key, self.sender, self.timeout_s = api_key, sender, timeout_s

    async def send(self, email: OutgoingEmail) -> str:
        payload: dict[str, object] = {
            "from": self.sender,
            "to": email.to,
            "subject": email.subject,
            "text": email.body,
        }
        if email.reply_to:
            payload["reply_to"] = email.reply_to
        if email.attachments:
            payload["attachments"] = [
                {"filename": a.filename, "content": base64.b64encode(a.content).decode()} for a in email.attachments
            ]
        try:
            async with httpx.AsyncClient(timeout=self.timeout_s) as client:
                response = await client.post(
                    RESEND_URL, json=payload, headers={"Authorization": f"Bearer {self._api_key}"}
                )
        except httpx.HTTPError as exc:
            raise EmailError("메일 서비스(Resend)에 연결할 수 없습니다.") from exc
        if response.status_code >= 400:
            logger.warning("email_failed provider=resend status=%d", response.status_code)
            raise EmailError(f"메일 서비스(Resend)가 요청을 거절했습니다 (HTTP {response.status_code}).")
        message_id = str(response.json().get("id", ""))
        _log_sent(self.provider, email, message_id)
        return message_id


class DemoSender:
    provider = "demo"

    async def send(self, email: OutgoingEmail) -> str:
        message_id = f"demo-{uuid4()}"
        _log_sent(self.provider, email, message_id)  # counts and sizes only, never the content
        return message_id


def create_email_sender(settings: Settings) -> EmailSender:
    if settings.email_provider == "demo":
        return DemoSender()
    if settings.email_provider == "resend":
        if not settings.resend_api_key:
            raise ValueError("EMAIL_PROVIDER=resend needs RESEND_API_KEY in api/.env")
        return ResendSender(settings.resend_api_key.get_secret_value(), settings.email_from)
    return MailpitSender(settings.smtp_host, settings.smtp_port, settings.email_from)
