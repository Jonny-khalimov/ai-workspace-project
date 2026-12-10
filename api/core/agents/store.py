"""Database access for agents.

READS run AS THE USER (`user_connection`, RLS): a user only ever sees their own runs,
actions and reports, and only their teams' documents and summaries.
WRITES to agent_runs / agent_actions / agent_reports / document_summaries use the backend's
own rights (`service_connection`), because users must not be able to write these tables
through the public API (e.g. mark their own action "approved" with an outside recipient).
Every write puts the VERIFIED user id (from the JWT) into the row.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from psycopg.types.json import Jsonb

from core.db import DbPool, service_connection, user_connection
from core.retrieval.query import HistoryMessage

type Claims = dict[str, Any]
type ActionType = Literal["send_email", "create_calendar_event"]
type ActionStatus = Literal["pending", "approved", "rejected", "expired", "executed", "failed"]
type RunStatus = Literal[
    "running", "waiting_approval", "complete", "rejected", "failed", "timeout", "step_limit", "stopped"
]

# Fixed namespace: action id = uuid5(namespace, "<run id>:<tool call id>"), so re-running the
# same graph step can never create a second action for the same tool call.
ACTION_NAMESPACE = UUID("6f1c2a8e-3d4b-4c5a-9e7f-0a1b2c3d4e5f")


def action_id_for(run_id: UUID, tool_call_id: str) -> UUID:
    return uuid.uuid5(ACTION_NAMESPACE, f"{run_id}:{tool_call_id}")


@dataclass(frozen=True)
class DocumentInfo:
    """A READY document the user can see (RLS), offered to the model by id + title."""

    id: UUID
    title: str
    team_id: UUID
    updated_at: datetime
    flagged_chunks: int = 0  # Step 11: chunks Prompt Guard flagged
    scan_done: bool = True  # False = not (fully) scanned yet


@dataclass(frozen=True)
class Member:
    """Someone in the user's organization = an allowed email recipient."""

    user_id: UUID
    full_name: str | None
    email: str


@dataclass(frozen=True)
class UserInfo:
    user_id: UUID
    org_id: UUID
    email: str | None
    full_name: str | None
    answer_language: str = "auto"  # Feature 2: profiles.answer_language (auto | ko | en)


@dataclass(frozen=True)
class ActionRecord:
    id: UUID
    run_id: UUID
    user_id: UUID
    type: ActionType
    proposed_payload: dict[str, Any]
    final_payload: dict[str, Any] | None
    status: ActionStatus
    expires_at: datetime
    decided_at: datetime | None
    executed_at: datetime | None
    result: dict[str, Any] | None
    error: str | None
    created_at: datetime
    # Step 11: set when the run that proposed this action read flagged / unscanned document text.
    risk: dict[str, Any] | None = None

    def effective_status(self, now: datetime | None = None) -> ActionStatus:
        """A pending action past its expiry IS expired, even before anyone wrote that down."""
        now = now or datetime.now(UTC)
        return "expired" if self.status == "pending" and self.expires_at <= now else self.status


@dataclass(frozen=True)
class RunRecord:
    id: UUID
    user_id: UUID
    conversation_id: UUID
    status: RunStatus
    question: str


_ACTION_COLUMNS = (
    "id, run_id, user_id, type, proposed_payload, final_payload, status, expires_at, decided_at, "
    "executed_at, result, error, created_at, risk"
)


class AgentStore:
    def __init__(self, pool: DbPool) -> None:
        self.pool = pool

    # ---- context for a run (as the user) ---------------------------------------------

    async def user_info(self, claims: Claims) -> UserInfo:
        async with user_connection(self.pool, claims) as conn:
            cur = await conn.execute(
                "select p.id, p.org_id, p.full_name, p.answer_language, u.email from public.org_member_emails() u "
                "join public.profiles p on p.id = u.user_id where p.id = auth.uid()"
            )
            row = await cur.fetchone()
        if row is None:
            raise LookupError("profile not found")
        return UserInfo(user_id=row["id"], org_id=row["org_id"], email=row["email"], full_name=row["full_name"],
                        answer_language=row["answer_language"])

    async def team_ids(self, claims: Claims) -> list[UUID]:
        async with user_connection(self.pool, claims) as conn:
            cur = await conn.execute("select team_id from public.team_members where user_id = auth.uid()")
            return [r["team_id"] for r in await cur.fetchall()]

    async def members(self, claims: Claims) -> list[Member]:
        async with user_connection(self.pool, claims) as conn:
            cur = await conn.execute("select user_id, full_name, email from public.org_member_emails()")
            rows = await cur.fetchall()
        return [Member(user_id=r["user_id"], full_name=r["full_name"], email=r["email"]) for r in rows]

    async def documents(
        self, claims: Claims, team_ids: list[UUID], limit: int = 50, *, include_private: bool = False,
        document_ids: list[UUID] | None = None,
    ) -> list[DocumentInfo]:
        """Ready documents the agent may use: team documents of `team_ids`, plus the user's own
        private documents when asked for (or when the question names them)."""
        async with user_connection(self.pool, claims) as conn:
            cur = await conn.execute(
                "select id, title, team_id, updated_at, injection_flagged_chunks, injection_scan_status "
                "from public.documents "
                "where status = 'ready' and ((owner_id is null and team_id = any(%s)) "
                "  or (owner_id = auth.uid() and (%s or id = any(%s)))) "
                "order by updated_at desc limit %s",
                (team_ids, include_private, document_ids or [], limit),
            )
            rows = await cur.fetchall()
        return [
            DocumentInfo(id=r["id"], title=r["title"], team_id=r["team_id"], updated_at=r["updated_at"],
                         flagged_chunks=r["injection_flagged_chunks"], scan_done=r["injection_scan_status"] == "done")
            for r in rows
        ]

    async def history(self, claims: Claims, conversation_id: UUID, max_messages: int) -> list[HistoryMessage]:
        """Earlier turns for the agent. Agent results (report id, compare) are added as a short
        note, so "send THAT report by email" can find the report id."""
        async with user_connection(self.pool, claims) as conn:
            cur = await conn.execute(
                """
                select role, content, metadata from (
                    select role, content, metadata, created_at from public.messages
                    where conversation_id = %s and role in ('user', 'assistant')
                          and (role = 'user' or status in ('complete', 'not_found'))
                    order by created_at desc limit %s
                ) recent order by created_at
                """,
                (conversation_id, max_messages),
            )
            rows = await cur.fetchall()
        history = []
        for r in rows:
            content = r["content"][:1500]
            for artifact in ((r["metadata"] or {}).get("agent") or {}).get("artifacts", []):
                if artifact.get("kind") == "report":
                    content += f"\n[작업 결과: 보고서 report_id={artifact['report_id']} 제목=\"{artifact['title']}\"]"
                elif artifact.get("kind") == "compare":
                    content += f"\n[작업 결과: 문서 비교 {artifact['doc_a']['title']} ↔ {artifact['doc_b']['title']}]"
            history.append(HistoryMessage(role=r["role"], content=content))
        return history

    # ---- runs --------------------------------------------------------------------------

    async def create_run(self, user: UserInfo, conversation_id: UUID, question: str) -> UUID:
        async with service_connection(self.pool) as conn:
            cur = await conn.execute(
                "insert into public.agent_runs (org_id, user_id, conversation_id, question) "
                "values (%s, %s, %s, %s) returning id",
                (user.org_id, user.user_id, conversation_id, question[:2000]),
            )
            row = await cur.fetchone()
        assert row is not None
        run_id: UUID = row["id"]
        return run_id

    async def update_run(
        self,
        run_id: UUID,
        *,
        status: RunStatus,
        steps: list[dict[str, Any]],
        llm_calls: int,
        models: list[str],
        error: str | None = None,
    ) -> None:
        async with service_connection(self.pool) as conn:
            await conn.execute(
                "update public.agent_runs set status = %s, steps = %s, llm_calls = llm_calls + %s, "
                "models = (select array(select distinct unnest(models || %s::text[]))), error = %s where id = %s",
                (status, Jsonb(steps), llm_calls, models, error, run_id),
            )

    async def get_run(self, claims: Claims, run_id: UUID) -> RunRecord | None:
        """As the user: someone else's run is simply not found (RLS)."""
        async with user_connection(self.pool, claims) as conn:
            cur = await conn.execute(
                "select id, user_id, conversation_id, status, question from public.agent_runs where id = %s",
                (run_id,),
            )
            row = await cur.fetchone()
        return RunRecord(**row) if row else None

    # ---- actions (audit log) -----------------------------------------------------------

    async def create_action(
        self, *, action_id: UUID, run_id: UUID, user: UserInfo, type: ActionType, payload: dict[str, Any], ttl: timedelta,
        risk: dict[str, Any] | None = None,
    ) -> ActionRecord:
        async with service_connection(self.pool) as conn:
            await conn.execute(
                "insert into public.agent_actions (id, run_id, org_id, user_id, type, proposed_payload, expires_at, risk) "
                "values (%s, %s, %s, %s, %s, %s, now() + %s, %s) on conflict (id) do nothing",
                (action_id, run_id, user.org_id, user.user_id, type, Jsonb(payload), ttl,
                 Jsonb(risk) if risk else None),
            )
            cur = await conn.execute(f"select {_ACTION_COLUMNS} from public.agent_actions where id = %s", (action_id,))
            row = await cur.fetchone()
        assert row is not None
        return ActionRecord(**row)

    async def get_action(self, claims: Claims, action_id: UUID) -> ActionRecord | None:
        """As the user: another user's action is not found (RLS), so it can't be approved."""
        async with user_connection(self.pool, claims) as conn:
            cur = await conn.execute(f"select {_ACTION_COLUMNS} from public.agent_actions where id = %s", (action_id,))
            row = await cur.fetchone()
        return ActionRecord(**row) if row else None

    async def decide_action(
        self, action_id: UUID, user_id: UUID, status: Literal["approved", "rejected", "expired"],
        final_payload: dict[str, Any] | None = None,
    ) -> bool:
        """pending -> approved/rejected/expired, only once (concurrent clicks: one wins).
        Approval also requires the action not to be expired, checked by the database clock."""
        expiry_rule = "and expires_at > now()" if status == "approved" else ""
        async with service_connection(self.pool) as conn:
            cur = await conn.execute(
                f"update public.agent_actions set status = %s, final_payload = %s, decided_at = now() "
                f"where id = %s and user_id = %s and status = 'pending' {expiry_rule} returning id",
                (status, Jsonb(final_payload) if final_payload is not None else None, action_id, user_id),
            )
            return await cur.fetchone() is not None

    async def claim_execution(self, action_id: UUID, user_id: UUID) -> dict[str, Any] | None:
        """Mark an APPROVED action as being executed and return its final payload. Returns None
        if it was already claimed: the email is never sent twice, even if a step re-runs."""
        async with service_connection(self.pool) as conn:
            cur = await conn.execute(
                "update public.agent_actions set executed_at = now() "
                "where id = %s and user_id = %s and status = 'approved' and executed_at is null "
                "returning final_payload",
                (action_id, user_id),
            )
            row = await cur.fetchone()
        return dict(row["final_payload"]) if row else None

    async def finish_action(
        self, action_id: UUID, *, ok: bool, result: dict[str, Any] | None = None, error: str | None = None
    ) -> None:
        async with service_connection(self.pool) as conn:
            await conn.execute(
                "update public.agent_actions set status = %s, result = %s, error = %s where id = %s",
                ("executed" if ok else "failed", Jsonb(result) if result is not None else None, error, action_id),
            )

    # ---- reports -----------------------------------------------------------------------

    async def save_report(
        self, *, user: UserInfo, run_id: UUID, topic: str, title: str, sections: dict[str, str], markdown: str,
        citations: list[dict[str, Any]],
    ) -> UUID:
        async with service_connection(self.pool) as conn:
            cur = await conn.execute(
                "insert into public.agent_reports (org_id, user_id, run_id, topic, title, sections, markdown, citations) "
                "values (%s, %s, %s, %s, %s, %s, %s, %s) returning id",
                (user.org_id, user.user_id, run_id, topic, title, Jsonb(sections), markdown, Jsonb(citations)),
            )
            row = await cur.fetchone()
        assert row is not None
        report_id: UUID = row["id"]
        return report_id

    async def get_report(self, claims: Claims, report_id: UUID) -> dict[str, Any] | None:
        async with user_connection(self.pool, claims) as conn:
            cur = await conn.execute(
                "select id, title, topic, sections, markdown, citations, created_at from public.agent_reports where id = %s",
                (report_id,),
            )
            row = await cur.fetchone()
        return dict(row) if row else None
