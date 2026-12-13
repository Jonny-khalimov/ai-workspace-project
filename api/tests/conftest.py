"""Shared fixtures for integration tests (they need `supabase start`)."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import httpx
import jwt
import psycopg
import pytest
from psycopg.rows import DictRow, dict_row

from app.config import get_settings
from core.email import EmailError, OutgoingEmail

settings = get_settings()


@dataclass
class SignedUpUser:
    user_id: UUID
    email: str
    full_name: str
    company_name: str
    access_token: str

    @property
    def claims(self) -> dict[str, Any]:
        # The token came straight from Supabase Auth, so reading it without
        # verification is fine here (the /me test verifies a real one).
        claims: dict[str, Any] = jwt.decode(self.access_token, options={"verify_signature": False})
        return claims


@dataclass
class FakeMailbox:
    """An EmailSender that keeps the mails in a list (or fails with a chosen code)."""

    provider: str = "fake"
    sent: list[OutgoingEmail] = field(default_factory=list)
    fail_with: str | None = None

    async def send(self, email: OutgoingEmail) -> str:
        if self.fail_with:
            raise EmailError("fake failure", self.fail_with)
        self.sent.append(email)
        return f"fake-{len(self.sent)}"


def auth_signup(email: str, data: dict[str, str]) -> httpx.Response:
    return httpx.post(
        f"{settings.supabase_url}/auth/v1/signup",
        headers={"apikey": settings.supabase_publishable_key},
        json={"email": email, "password": "test-password-123", "data": data},
    )


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def admin_db() -> Iterator[psycopg.Connection[DictRow]]:
    """Superuser connection (bypasses RLS). Only for test setup and cleanup."""
    with psycopg.connect(settings.database_url, row_factory=dict_row, autocommit=True) as conn:
        yield conn


@pytest.fixture
def sign_up(admin_db: psycopg.Connection[DictRow]) -> Iterator[Callable[[str], SignedUpUser]]:
    """Sign up real users through Supabase Auth; delete them (and their orgs) afterwards."""
    created: list[UUID] = []

    def _sign_up(company_name: str, worker_key: str | None = None, email: str | None = None) -> SignedUpUser:
        """Without worker_key: "Register a company" (new organization, the user is its admin).
        With worker_key: "Join as an employee" (email must be the one the key was made for)."""
        email = email or f"test-{uuid4().hex[:12]}@example.com"
        full_name = f"Tester {company_name}"
        data = {"full_name": full_name, "company_name": company_name, "signup_type": "company"}
        if worker_key:
            data |= {"signup_type": "worker", "worker_key": worker_key}
        response = auth_signup(email, data)
        response.raise_for_status()
        body = response.json()
        user = SignedUpUser(
            user_id=UUID(body["user"]["id"]),
            email=email,
            full_name=full_name,
            company_name=company_name,
            access_token=body["access_token"],
        )
        created.append(user.user_id)
        return user

    yield _sign_up

    for user_id in created:
        admin_db.execute(
            "delete from public.organizations where id = "
            "(select org_id from public.profiles where id = %s)",
            (user_id,),
        )
        admin_db.execute("delete from auth.users where id = %s", (user_id,))
