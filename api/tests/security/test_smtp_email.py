"""Offline: the SMTP sender (TLS before the password, friendly errors, nothing secret in logs)."""

import logging
import smtplib
import ssl
from typing import Any

import pytest

import core.email as email_module
from app.activity import device_summary, mask_email
from app.config import Settings, production_problems
from core.email import EmailError, OutgoingEmail, SmtpSender, create_email_sender

pytestmark = pytest.mark.anyio
DUMMY_LOGIN = "abcdefghijklmnop"
MAIL = OutgoingEmail(to=["kim@example.com"], subject="제목", body="BODY-TEXT 7KD-M4QX-9TPA")


class FakeSMTP:
    """Records the calls in order; `fail` = (method name, exception)."""

    calls: list[str] = []
    fail: tuple[str, Exception] | None = None

    def __init__(self, host: str, port: int, timeout: float, **kwargs: Any) -> None:
        assert timeout > 0
        type(self).calls = [f"{type(self).__name__}:{port}"]
        if "context" in kwargs:
            assert kwargs["context"].verify_mode == ssl.CERT_REQUIRED

    def __enter__(self) -> "FakeSMTP":
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def _step(self, name: str) -> None:
        self.calls.append(name)
        if FakeSMTP.fail and FakeSMTP.fail[0] == name:
            raise FakeSMTP.fail[1]

    def starttls(self, context: ssl.SSLContext) -> None:
        assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
        self._step("starttls")

    def login(self, user: str, password: str) -> None:
        assert (user, password) == ("me@gmail.com", DUMMY_LOGIN)
        self._step("login")

    def send_message(self, message: Any) -> None:
        self._step("send")


class FakeSMTPSSL(FakeSMTP):
    pass


@pytest.fixture(autouse=True)
def fake_smtp(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeSMTP.fail = None
    monkeypatch.setattr(email_module.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(email_module.smtplib, "SMTP_SSL", FakeSMTPSSL)


def sender(port: int = 587) -> SmtpSender:
    return SmtpSender("smtp.gmail.com", port, "me@gmail.com", DUMMY_LOGIN, "AI Workspace <me@gmail.com>")


async def test_the_password_is_only_sent_over_tls() -> None:
    message_id = await sender().send(MAIL)
    assert FakeSMTP.calls == ["FakeSMTP:587", "starttls", "login", "send"]
    assert message_id.endswith("@gmail.com>")
    await sender(465).send(MAIL)
    assert FakeSMTPSSL.calls == ["FakeSMTPSSL:465", "login", "send"]


async def test_no_tls_means_no_login() -> None:
    FakeSMTP.fail = ("starttls", smtplib.SMTPNotSupportedError("no STARTTLS"))
    with pytest.raises(EmailError):
        await sender().send(MAIL)
    assert "login" not in FakeSMTP.calls


@pytest.mark.parametrize(("step", "error", "code"), [
    ("login", smtplib.SMTPAuthenticationError(535, b"5.7.8 me@gmail.com not accepted"), "email_auth_failed"),
    ("send", smtplib.SMTPRecipientsRefused({"kim@example.com": (550, b"no")}), "email_recipient_refused"),
    ("send", smtplib.SMTPDataError(550, b"5.4.5 Daily user sending limit exceeded"), "email_limit_reached"),
    ("send", smtplib.SMTPDataError(554, b"rejected"), "email_send_failed"),
    ("starttls", TimeoutError("timed out"), "email_server_unreachable"),
    ("send", smtplib.SMTPServerDisconnected("bye"), "email_server_unreachable"),
])
async def test_errors_are_friendly_and_leak_nothing(
    step: str, error: Exception, code: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    FakeSMTP.fail = (step, error)
    with pytest.raises(EmailError) as caught:
        await sender().send(MAIL)
    assert caught.value.code == code
    for text in (str(caught.value), caplog.text):
        for private in (DUMMY_LOGIN, "BODY-TEXT", "7KD-M4QX-9TPA", "kim@example.com", "me@gmail.com"):
            assert private not in text


def test_settings_require_credentials_and_hide_the_password() -> None:
    def make(**values: Any) -> Settings:
        return Settings(_env_file=None, email_provider="smtp", **values)  # type: ignore[call-arg]

    with pytest.raises(ValueError, match="SMTP_PASSWORD"):
        create_email_sender(make())
    problems = " ".join(production_problems(make()))
    assert "SMTP_PASSWORD" in problems and "SMTP_HOST" in problems
    good = make(smtp_host="smtp.gmail.com", smtp_port=587, smtp_username="me@gmail.com", smtp_password=DUMMY_LOGIN)
    assert "SMTP" not in " ".join(production_problems(good))
    assert isinstance(create_email_sender(good), SmtpSender)
    assert DUMMY_LOGIN not in repr(good)


def test_mask_email_and_device_summary() -> None:
    assert mask_email("Hong@Example.com") == "h***@example.com"
    assert mask_email("홍길동@example.com") == "홍***@example.com"
    assert mask_email("not-an-email") == "***"
    mac = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
    assert device_summary(mac + "Chrome/140.0.0.0 Safari/537.36") == "Chrome · macOS"
    assert device_summary(mac + "Chrome/140.0.0.0 Safari/537.36 Edg/140.0") == "Edge · macOS"
    assert device_summary("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Version/18.0 Safari/604.1") == "Safari · iPhone"
    assert device_summary("curl/8") is None and device_summary(None) is None
