"""A SEPARATE, throw-away eval organization for every evaluation run.

    create_eval_org()  signs up a new user through local Supabase Auth (the normal signup trigger
                       creates the organization, its 'General' team and the profile), then adds one
                       team per ingestion config.
    delete_eval_org()  deletes that organization (documents, chunks, teams cascade) and its user.
    cleanup_leftovers() removes eval orgs left behind by a crashed run.

Safety: everything is identified by BOTH the organization name prefix "[EVAL] " AND user emails
"eval-run-…@example.com". Cleanup never deletes an organization that has any other member, so it
cannot touch your own account's data. Searches run AS the eval user (RLS applies), like the app.

Usage:  uv run python -m evals.eval_org --cleanup     (remove leftovers; prints what it deletes)
"""

import argparse
import asyncio
import logging
import secrets
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import httpx

from app.config import Settings, get_settings
from core.db import DbPool, create_pool

logger = logging.getLogger(__name__)

ORG_PREFIX = "[EVAL] "
EMAIL_PREFIX = "eval-run-"
EMAIL_DOMAIN = "@example.com"


@dataclass
class EvalOrg:
    org_id: UUID
    user_id: UUID
    default_team_id: UUID
    teams: dict[str, UUID] = field(default_factory=dict)  # ingestion key -> team id

    @property
    def claims(self) -> dict[str, Any]:
        return {"sub": str(self.user_id), "role": "authenticated"}


def _is_local(settings: Settings) -> bool:
    return any(h in settings.supabase_url for h in ("127.0.0.1", "localhost")) and any(
        h in settings.database_url for h in ("127.0.0.1", "localhost")
    )


def random_password() -> str:
    """A random password nobody needs (the runner uses the user's id as RLS claims). Supabase Auth
    requires a letter AND a digit: token_urlsafe alone has no digit ~0.4% of the time (flaky CI)."""
    return f"Ev{secrets.token_urlsafe(24)}7"


async def create_eval_org(pool: DbPool, settings: Settings, label: str) -> EvalOrg:
    if not _is_local(settings):
        raise SystemExit("Evaluation runs only against the LOCAL Supabase stack (SUPABASE_URL/DATABASE_URL).")
    email = f"{EMAIL_PREFIX}{secrets.token_hex(6)}{EMAIL_DOMAIN}"
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            f"{settings.supabase_url}/auth/v1/signup",
            headers={"apikey": settings.supabase_publishable_key},
            json={"email": email, "password": random_password(),
                  "data": {"full_name": "Eval Runner", "company_name": f"{ORG_PREFIX}(주)한빛테크 {label}"[:100]}},
        )
    if response.status_code >= 400:
        raise SystemExit(f"Could not create the eval user (HTTP {response.status_code}): {response.text[:300]}")
    user_id = UUID(response.json()["user"]["id"])
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select p.org_id, tm.team_id from public.profiles p "
            "join public.team_members tm on tm.user_id = p.id where p.id = %s",
            (user_id,),
        )
        row = await cur.fetchone()
    if row is None:
        raise SystemExit("The signup trigger did not create an organization for the eval user.")
    return EvalOrg(org_id=row["org_id"], user_id=user_id, default_team_id=row["team_id"])


async def add_team(pool: DbPool, org: EvalOrg, key: str, name: str) -> UUID:
    """One team per ingestion config (superuser connection: eval setup only)."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "insert into public.teams (org_id, name) values (%s, %s) returning id", (org.org_id, f"eval {name}"[:60])
        )
        row = await cur.fetchone()
        assert row is not None
        await conn.execute("insert into public.team_members (team_id, user_id) values (%s, %s)", (row["id"], org.user_id))
    org.teams[key] = row["id"]
    return UUID(str(row["id"]))


async def delete_eval_org(pool: DbPool, org: EvalOrg) -> None:
    async with pool.connection() as conn:
        await conn.execute("delete from public.organizations where id = %s and name like %s",
                           (org.org_id, ORG_PREFIX + "%"))
        await conn.execute("delete from auth.users where id = %s and email like %s",
                           (org.user_id, EMAIL_PREFIX + "%" + EMAIL_DOMAIN))


async def cleanup_leftovers(pool: DbPool, *, dry_run: bool = False) -> list[str]:
    """Delete eval orgs from crashed runs. Only orgs named "[EVAL] …" whose members are ALL eval users."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            select o.id, o.name, array_agg(u.email) as emails, array_agg(u.id) as user_ids
            from public.organizations o
            join public.profiles p on p.org_id = o.id
            join auth.users u on u.id = p.id
            where o.name like %s
            group by o.id, o.name
            """,
            (ORG_PREFIX + "%",),
        )
        rows = await cur.fetchall()
        deleted = []
        for row in rows:
            if not all(e and e.startswith(EMAIL_PREFIX) and e.endswith(EMAIL_DOMAIN) for e in row["emails"]):
                logger.warning("skipping %s: it has non-eval members", row["name"])
                continue
            deleted.append(row["name"])
            if not dry_run:
                await conn.execute("delete from public.organizations where id = %s", (row["id"],))
                await conn.execute("delete from auth.users where id = any(%s::uuid[])", (row["user_ids"],))
    return deleted


async def _main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cleanup", action="store_true", help="delete leftover eval organizations")
    parser.add_argument("--dry-run", action="store_true", help="only list what --cleanup would delete")
    args = parser.parse_args()
    if not args.cleanup:
        parser.print_help()
        return
    settings = get_settings()
    pool = create_pool(settings.database_url)
    await pool.open()
    try:
        deleted = await cleanup_leftovers(pool, dry_run=args.dry_run)
        verb = "would delete" if args.dry_run else "deleted"
        print(f"{verb} {len(deleted)} eval organization(s)" + "".join(f"\n  {n}" for n in deleted))
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(_main())
