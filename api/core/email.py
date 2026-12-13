"""Sending email (shared core). Interchangeable senders behind one small interface:

- MailpitSender: plain SMTP to the local Supabase Mailpit. Nothing leaves the machine; the
  mails are visible at http://127.0.0.1:54324. The default for local development.
- ResendSender: the Resend HTTP API, for real delivery (needs an API key and a verified
  sender domain).
- SmtpSender: any real mail server with a login, always over TLS (production: Gmail with an
  App Password, so no domain of our own is needed).
- DemoSender: sends nothing. The approved email stays visible in the app (the approval card),
  marked "demo". The default of the Docker image until real mail is configured.

Privacy: we never log the body, attachments or password, only the recipient count and sizes.
"""

import asyncio
import base64
import logging
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import make_msgid, parseaddr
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
    """Sending failed; the message is safe to show the user.

    `code` says why (admins see it as the reason of a "key email failed" event):
    email_send_failed, email_auth_failed, email_recipient_refused, email_server_unreachable,
    email_limit_reached."""

    def __init__(self, message: str, code: str = "email_send_failed") -> None:
        super().__init__(message)
        self.code = code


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


def build_message(sender: str, email: OutgoingEmail) -> EmailMessage:
    """The SMTP message. EmailMessage refuses line breaks in headers (no header injection)."""
    message = EmailMessage()
    message["From"] = sender
    message["To"] = ", ".join(email.to)
    message["Subject"] = email.subject
    message["Message-ID"] = make_msgid(domain=parseaddr(sender)[1].rpartition("@")[2] or "ai-workspace.local")
    if email.reply_to:
        message["Reply-To"] = email.reply_to
    message.set_content(email.body)
    for item in email.attachments:
        main, _, sub = item.mime_type.partition("/")
        message.add_attachment(item.content, maintype=main, subtype=sub or "octet-stream", filename=item.filename)
    return message


class MailpitSender:
    provider = "mailpit"

    def __init__(self, host: str, port: int, sender: str, timeout_s: float = 10.0) -> None:
        self.host, self.port, self.sender, self.timeout_s = host, port, sender, timeout_s

    def _send_sync(self, message: EmailMessage) -> None:
        with smtplib.SMTP(self.host, self.port, timeout=self.timeout_s) as smtp:
            smtp.send_message(message)

    async def send(self, email: OutgoingEmail) -> str:
        message = build_message(self.sender, email)
        try:
            # smtplib is blocking: run it in a worker thread.
            await asyncio.to_thread(self._send_sync, message)
        except (OSError, smtplib.SMTPException) as exc:
            logger.warning("email_failed provider=mailpit error=%s", type(exc).__name__)
            raise EmailError("메일 서버(Mailpit)에 연결할 수 없습니다. `supabase start`가 실행 중인지 확인하세요.",
                             "email_server_unreachable") from exc
        message_id = str(message["Message-ID"])
        _log_sent(self.provider, email, message_id)
        return message_id


def smtp_error(exc: Exception) -> EmailError:
    """What went wrong, in words a user can act on. Never the server's own text: it can contain
    addresses or account details."""
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return EmailError("메일 서버 로그인에 실패했습니다. 관리자는 SMTP 설정을 확인하세요.", "email_auth_failed")
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return EmailError("받는 사람 주소를 메일 서버가 거절했습니다. 주소를 확인하세요.", "email_recipient_refused")
    if isinstance(exc, smtplib.SMTPResponseException):
        text = exc.smtp_error.decode(errors="replace") if isinstance(exc.smtp_error, bytes) else str(exc.smtp_error)
        # Gmail: "550 5.4.5 Daily user sending limit exceeded", "421/454 4.7.0 Too many ..."
        if "5.4.5" in text or "limit" in text.lower() or "too many" in text.lower():
            return EmailError("메일 발송 한도에 도달했습니다. 나중에 다시 시도하세요.", "email_limit_reached")
        return EmailError("메일 서버가 메일을 거절했습니다.")
    if isinstance(exc, (OSError, smtplib.SMTPServerDisconnected)):  # OSError: DNS, refused, timeout, TLS
        return EmailError("메일 서버에 연결할 수 없습니다. 잠시 후 다시 시도하세요.", "email_server_unreachable")
    return EmailError("메일을 보내지 못했습니다.")


class SmtpSender:
    """A real SMTP server with a login. The connection is ALWAYS encrypted before the password is
    sent: port 465 = TLS from the start, any other port (587) = STARTTLS, and the server's
    certificate is checked. If TLS fails we stop; there is no plain-text fallback."""

    provider = "smtp"

    def __init__(
        self, host: str, port: int, username: str, password: str, sender: str, timeout_s: float = 10.0
    ) -> None:
        self.host, self.port, self.username, self.sender, self.timeout_s = host, port, username, sender, timeout_s
        self._password = password

    def _send_sync(self, message: EmailMessage) -> None:
        context = ssl.create_default_context()
        if self.port == 465:
            with smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout_s, context=context) as smtp:
                smtp.login(self.username, self._password)
                smtp.send_message(message)
            return
        with smtplib.SMTP(self.host, self.port, timeout=self.timeout_s) as smtp:
            smtp.starttls(context=context)
            smtp.login(self.username, self._password)
            smtp.send_message(message)

    async def send(self, email: OutgoingEmail) -> str:
        message = build_message(self.sender, email)
        try:
            await asyncio.to_thread(self._send_sync, message)
        except (OSError, smtplib.SMTPException) as exc:  # every smtplib error is an OSError too
            error = smtp_error(exc)
            # Only the class and our code: the exception text may repeat addresses.
            logger.warning("email_failed provider=smtp error=%s code=%s", type(exc).__name__, error.code)
            raise error from None  # `from None`: the original text must not reach a traceback log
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
            raise EmailError("메일 서비스(Resend)에 연결할 수 없습니다.", "email_server_unreachable") from exc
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
    if settings.email_provider == "smtp":
        if not settings.smtp_username or not settings.smtp_password:
            raise ValueError("EMAIL_PROVIDER=smtp needs SMTP_USERNAME and SMTP_PASSWORD")
        return SmtpSender(settings.smtp_host, settings.smtp_port, settings.smtp_username,
                          settings.smtp_password.get_secret_value(), settings.email_from)
    return MailpitSender(settings.smtp_host, settings.smtp_port, settings.email_from)
