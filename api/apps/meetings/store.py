"""Reading and writing a meeting's content. Every function gets a connection that already runs AS
THE USER (core.db.user_connection), so RLS decides what exists for them."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from apps.meetings.content import ActionRow, MeetingContent, owner_text
from apps.meetings.minutes import ActionItem, Language, Minutes
from apps.meetings.owners import Person
from core.audio.models import Segment, SpokenSegment
from core.db import DbConnection


@dataclass(frozen=True)
class People:
    members: list[Person]

    def named(self, member_id: UUID | str | None) -> str | None:
        return next((p.name for p in self.members if str(p.member_id) == str(member_id)), None)


async def organization_people(conn: DbConnection) -> People:
    cur = await conn.execute("select id, full_name from public.profiles where full_name is not null")  # RLS: my org
    return People([Person(r["id"], r["full_name"]) for r in await cur.fetchall()])


def participant_names(participants: Sequence[dict[str, Any]], people: People) -> list[str]:
    """A member's CURRENT name; free-text names (and people who left) as they were typed."""
    return [people.named(p.get("member_id")) or p["name"] for p in participants]


async def save_transcript(conn: DbConnection, meeting_id: UUID, segments: Sequence[Segment]) -> None:
    await conn.execute("delete from public.transcript_segments where meeting_id = %s", (meeting_id,))
    async with conn.cursor() as cur:
        await cur.executemany(
            "insert into public.transcript_segments (meeting_id, idx, start_s, end_s, text) values (%s, %s, %s, %s, %s)",
            [(meeting_id, i, s.start, max(s.start, s.end), s.text) for i, s in enumerate(segments)],
        )


async def load_segments(conn: DbConnection, meeting_id: UUID) -> list[SpokenSegment]:
    cur = await conn.execute(
        "select start_s, end_s, speaker_label, text from public.transcript_segments where meeting_id = %s order by idx",
        (meeting_id,),
    )
    return [SpokenSegment(start=r["start_s"], end=r["end_s"], speaker=r["speaker_label"], text=r["text"])
            for r in await cur.fetchall()]


async def save_speakers(conn: DbConnection, meeting_id: UUID, labels: Sequence[str]) -> None:
    await conn.execute(
        """
        update public.transcript_segments s set speaker_label = x.label
        from unnest(%s::text[]) with ordinality as x(label, n)
        where s.meeting_id = %s and s.idx = x.n - 1
        """,
        (list(labels), meeting_id),
    )


async def latest_minutes(conn: DbConnection, meeting_id: UUID) -> dict[str, Any] | None:
    cur = await conn.execute(
        """
        select n.version, n.data, n.language, n.created_at, n.created_by, p.full_name as created_by_name
        from public.meeting_minutes n left join public.profiles p on p.id = n.created_by
        where n.meeting_id = %s order by n.version desc limit 1
        """,
        (meeting_id,),
    )
    return await cur.fetchone()


async def add_minutes(
    conn: DbConnection, meeting_id: UUID, minutes: Minutes, language: Language, created_by: UUID | None
) -> int:
    """Save a NEW version; older ones stay. Two people saving at once: the unique key refuses one."""
    cur = await conn.execute(
        """
        insert into public.meeting_minutes (meeting_id, version, data, language, created_by)
        select %s, coalesce(max(version), 0) + 1, %s, %s, %s from public.meeting_minutes where meeting_id = %s
        returning version
        """,
        (meeting_id, Jsonb(minutes.model_dump(mode="json")), language, created_by, meeting_id),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row["version"])


async def replace_actions(conn: DbConnection, meeting_id: UUID, items: Sequence[ActionItem]) -> None:
    await conn.execute("delete from public.action_items where meeting_id = %s", (meeting_id,))
    async with conn.cursor() as cur:
        await cur.executemany(
            """
            insert into public.action_items (meeting_id, position, owner_member_id, owner_name, owner_confirmed, task,
                                             due_date, segment_refs)
            values (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [(meeting_id, i, a.owner_member_id, a.owner_name, a.owner_confirmed, a.task, a.due_date, a.refs)
             for i, a in enumerate(items)],
        )


async def load_actions(conn: DbConnection, meeting_id: UUID) -> list[dict[str, Any]]:
    cur = await conn.execute(
        """
        select a.id, a.owner_member_id, coalesce(p.full_name, a.owner_name) as owner_name, a.owner_confirmed, a.task,
               a.due_date, a.status, a.segment_refs
        from public.action_items a left join public.profiles p on p.id = a.owner_member_id
        where a.meeting_id = %s order by a.position, a.created_at
        """,
        (meeting_id,),
    )
    return await cur.fetchall()


async def load_content(conn: DbConnection, meeting_id: UUID) -> MeetingContent | None:
    """Everything that is indexed, translated or exported. None = not visible or no minutes yet."""
    cur = await conn.execute("select id, title, meeting_date from public.meetings where id = %s", (meeting_id,))
    meeting = await cur.fetchone()
    minutes = await latest_minutes(conn, meeting_id)
    if meeting is None or minutes is None:
        return None
    actions = await load_actions(conn, meeting_id)
    return MeetingContent(
        meeting_id=meeting_id, title=meeting["title"], meeting_date=meeting["meeting_date"],
        language=minutes["language"], minutes=Minutes.model_validate(minutes["data"]),
        actions=[ActionRow(owner_text(a["owner_name"], a["owner_confirmed"], minutes["language"]), a["task"],
                           a["due_date"], a["status"] == "done", a["segment_refs"])
                 for a in actions],
        segments=await load_segments(conn, meeting_id),
    )
