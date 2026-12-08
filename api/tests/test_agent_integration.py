"""Step 10 against the local Supabase stack: the Postgres checkpointer survives a "restart",
agent tables are protected by RLS (read own rows only, no writes through the API roles), and
an approved email really arrives in the local Mailpit.

The model is scripted (no LLM quota). Run with:  uv run pytest -m integration tests/test_agent_integration.py
"""

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg.rows import DictRow

from app.config import get_settings
from core.agents.service import AgentService, open_checkpointer
from core.agents.store import AgentStore
from core.agents.tools.base import AgentConfig
from core.db import DbPool, create_pool, user_connection
from core.email import MailpitSender
from core.rag.store import PgChatStore
from tests.agents.fakes import FakeSearch, ScriptedModel, agent_gateway, by_name, call, collect, turn
from tests.conftest import SignedUpUser

pytestmark = [pytest.mark.integration, pytest.mark.anyio]
settings = get_settings()


@pytest.fixture
async def pool() -> AsyncIterator[DbPool]:
    db = create_pool(settings.database_url)
    await db.open(wait=True)
    try:
        yield db
    finally:
        await db.close()


async def service_with_new_checkpointer(pool: DbPool, model: ScriptedModel) -> tuple[AgentService, Any]:
    checkpointer, checkpoint_pool = await open_checkpointer(settings.database_url)
    service = AgentService(
        pool=pool, gateway=agent_gateway(model), searcher_factory=lambda _gw: FakeSearch(), checkpointer=checkpointer,
        email=MailpitSender(settings.smtp_host, settings.smtp_port, settings.email_from), chat_store=PgChatStore(pool),
        config=AgentConfig(),
    )
    return service, checkpoint_pool


async def mailpit_messages(subject: str) -> list[dict[str, Any]]:
    async with httpx.AsyncClient(base_url=settings.mailpit_url, timeout=5) as client:
        for _ in range(20):  # delivery is asynchronous: poll for up to ~2 s
            found = (await client.get("/api/v1/search", params={"query": f'subject:"{subject}"'})).json()["messages"]
            if found:
                return list(found)
            await asyncio.sleep(0.1)
    return []


async def test_checkpoint_survives_restart_and_email_arrives_in_mailpit(
    pool: DbPool, sign_up: Callable[[str], SignedUpUser], admin_db: psycopg.Connection[DictRow]
) -> None:
    user = sign_up("Agent Checkpoint Co")
    subject = f"연차 보고서 {uuid4().hex[:8]}"
    model = ScriptedModel([
        turn(call("send_email", to=[user.email], subject=subject, body="안녕하세요.\n보고서를 보내드립니다.")),
        turn(text="메일을 보냈습니다."),
    ])

    # 1. The first "server": runs until the approval interrupt, then shuts down.
    first, first_pool = await service_with_new_checkpointer(pool, model)
    agent_turn = await first.start_turn("이 내용을 나에게 메일로 보내줘", user.claims, [])
    events = await collect(first.stream(agent_turn))
    await first_pool.close()
    approval = by_name(events, "approval_required")[0]
    saved = admin_db.execute(
        "select count(*) as n from agent_checkpoints.checkpoints where thread_id = %s", (str(agent_turn.run_id),)
    ).fetchone()
    assert saved and saved["n"] > 0  # the paused state is in Postgres, in its own schema
    assert await mailpit_messages(subject) == []  # nothing sent before approval

    # 2. The user approves; a NEW service + checkpointer (= after a restart) resumes the run.
    store = AgentStore(pool)
    action = await store.get_action(user.claims, approval["action_id"])
    assert action is not None and action.status == "pending"
    assert await store.decide_action(action.id, user.user_id, "approved", action.proposed_payload)
    second, second_pool = await service_with_new_checkpointer(pool, model)
    try:
        resumed = await collect(second.resume(user.claims, action))
    finally:
        await second_pool.close()
    assert by_name(resumed, "citations")[-1]["content"] == "메일을 보냈습니다."

    messages = await mailpit_messages(subject)
    assert len(messages) == 1 and messages[0]["To"][0]["Address"] == user.email
    row = admin_db.execute("select status, result, executed_at from public.agent_actions where id = %s", (action.id,)).fetchone()
    assert row and row["status"] == "executed" and row["result"]["provider"] == "mailpit" and row["executed_at"]
    run = admin_db.execute("select status, llm_calls from public.agent_runs where id = %s", (agent_turn.run_id,)).fetchone()
    assert run and run["status"] == "complete" and run["llm_calls"] == 2
    assert "body" not in str(row["result"])  # the audit result never stores the email body


async def test_agent_tables_rls_and_no_writes_through_api_roles(
    pool: DbPool, sign_up: Callable[[str], SignedUpUser]
) -> None:
    alice, mallory = sign_up("Agent RLS A"), sign_up("Agent RLS B")
    store = AgentStore(pool)
    chat = PgChatStore(pool)
    conversation_id, _ = await chat.ensure_conversation(alice.claims, None, "t")
    me = await store.user_info(alice.claims)
    run_id = await store.create_run(me, conversation_id, "메일 보내줘")
    from datetime import timedelta

    action = await store.create_action(action_id=uuid4(), run_id=run_id, user=me, type="send_email",
                                       payload={"to": [alice.email], "subject": "s", "body": "b"}, ttl=timedelta(minutes=30))

    assert await store.get_action(alice.claims, action.id) is not None
    assert await store.get_action(mallory.claims, action.id) is None  # RLS: invisible to another user
    assert await store.get_run(mallory.claims, run_id) is None

    # The API role can't forge an approval or rewrite the audit log, even for its OWN action.
    for sql in (
        "update public.agent_actions set status = 'approved', final_payload = '{\"to\":[\"x@evil.com\"]}' where id = %s",
        "delete from public.agent_actions where id = %s",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            async with user_connection(pool, alice.claims) as conn:
                await conn.execute(sql, (action.id,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        async with user_connection(pool, alice.claims) as conn:
            await conn.execute("select * from agent_checkpoints.checkpoints limit 1")

    # The allowlist function returns only the caller's own organization.
    alice_members = {m.email for m in await store.members(alice.claims)}
    assert alice.email in alice_members and mallory.email not in alice_members
