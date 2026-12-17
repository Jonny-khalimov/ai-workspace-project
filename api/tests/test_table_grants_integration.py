"""Table permissions of the `authenticated` role (needs `supabase start`).

Production once failed with "permission denied for table documents": the migrations relied on
default grants that the local stack has and new Supabase cloud projects do not. These tests pin the
exact grants, so a missing (or too generous) one fails here and not in production.
"""

import psycopg
import pytest
from psycopg.rows import DictRow

pytestmark = pytest.mark.integration

PRIVILEGES = ["SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE"]

TABLE_GRANTS = {
    "organizations": {"SELECT", "UPDATE"},
    "profiles": {"SELECT"},
    "teams": {"SELECT", "INSERT", "UPDATE", "DELETE"},
    "team_members": {"SELECT", "INSERT", "DELETE"},
    "documents": {"SELECT", "INSERT", "UPDATE", "DELETE"},
    "chunks": {"SELECT", "INSERT", "UPDATE", "DELETE"},
    "answer_cache": {"SELECT", "INSERT", "UPDATE", "DELETE"},
    "conversations": {"SELECT", "INSERT", "DELETE"},
    "messages": {"SELECT", "INSERT", "DELETE"},
    "activity_events": {"SELECT"},  # nobody can forge or hide an event
    "meetings": {"SELECT", "DELETE"},  # insert and update: single columns only
    "transcript_segments": {"SELECT", "INSERT", "DELETE"},
    "meeting_minutes": {"SELECT", "INSERT"},  # a saved version never changes
    "action_items": {"SELECT", "INSERT", "UPDATE", "DELETE"},
    "meeting_jobs": set(),  # holds a signed link to the recording: backend only
    "meeting_audio_chunks": set(),
    "lease_events": set(),  # admins only get daily totals, from public.lease_usage()
    "career_events": set(),
    "job_openings": {"SELECT", "DELETE"},  # insert and update: single columns only
    "applicants": {"DELETE"},  # select: the ranking columns only; details come from open_applicant(), which writes the log
    "applicant_identities": set(),  # names and contact data: only reveal_applicant() returns them
    "applicant_jobs": set(),
    "hiring_audit_log": {"SELECT"},
}

# Tables where a user may update only these columns.
UPDATE_COLUMNS = {
    "profiles": {"full_name", "answer_language", "activity_read_at"},
    "conversations": {"title", "updated_at"},
    "messages": {"feedback", "feedback_comment"},
    "transcript_segments": {"speaker_label", "speaker_member_id"},
    # Not here: org_id, created_by, closed_at.
    "job_openings": {"title", "description", "criteria", "min_years", "education", "portfolio_weight", "status"},
    "applicants": set(),
    # Not here: consent_*, audio_path, audio_delete_after, created_by, owner_id, team_id.
    "meetings": {"title", "meeting_date", "participants", "audio_size", "duration_s", "status", "processing_stage",
                 "chunks_total", "chunks_done", "waiting_until", "error_code", "speaker_source", "updated_at"},
}


@pytest.mark.parametrize("table", TABLE_GRANTS)
def test_authenticated_has_exactly_the_granted_privileges(admin_db: psycopg.Connection[DictRow], table: str) -> None:
    rows = admin_db.execute(
        "select p from unnest(%s::text[]) p where has_table_privilege('authenticated', %s, p)",
        (PRIVILEGES, f"public.{table}"),
    ).fetchall()
    assert {row["p"] for row in rows} == TABLE_GRANTS[table]


@pytest.mark.parametrize("table", UPDATE_COLUMNS)
def test_authenticated_updates_only_the_allowed_columns(admin_db: psycopg.Connection[DictRow], table: str) -> None:
    rows = admin_db.execute(
        """
        select attname from pg_attribute
        where attrelid = %s::regclass and attnum > 0 and not attisdropped
          and has_column_privilege('authenticated', attrelid, attnum, 'UPDATE')
        """,
        (f"public.{table}",),
    ).fetchall()
    assert {row["attname"] for row in rows} == UPDATE_COLUMNS[table]


def test_every_table_with_a_policy_for_logged_in_users_has_a_grant(
    admin_db: psycopg.Connection[DictRow],
) -> None:
    """A policy without a matching GRANT is useless: the query fails before RLS is checked."""
    rows = admin_db.execute(
        """
        -- materialized: the schema filter must run first. PostgreSQL may reorder conditions, and then it
        -- asked for the privileges of "public.objects" (a policy of the storage schema).
        with policies as materialized (
          select distinct tablename, cmd from pg_policies
          where schemaname = 'public' and 'authenticated' = any(roles) and cmd <> 'ALL'
        )
        select * from policies
        where not has_table_privilege('authenticated', 'public.' || tablename, cmd)
          and not (cmd in ('SELECT', 'INSERT', 'UPDATE')
                   and has_any_column_privilege('authenticated', 'public.' || tablename, cmd))
        """
    ).fetchall()
    assert rows == []
