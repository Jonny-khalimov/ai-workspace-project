"""Re-embed chunks that have no vector, or a vector from a different model than the current
setting (GEMINI_EMBEDDING_MODEL). Use it after changing the embedding model, or to finish
documents whose embedding was stopped by the quota.

Run from api/:
  uv run python scripts/reembed.py --dry-run              # all documents: only show what would change
  uv run python scripts/reembed.py --team-id <uuid>       # one team
  uv run python scripts/reembed.py                        # all documents

This is an OPERATOR script: it connects with DATABASE_URL (the local superuser), so RLS
does not apply. Never expose it through the API.
"""

import argparse
import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # allow `import app`, `import core`

import psycopg  # noqa: E402
from psycopg.rows import DictRow, dict_row  # noqa: E402

from app.config import get_settings  # noqa: E402
from apps.documents.embedding import STALE_CHUNK_SQL, embed_document  # noqa: E402
from core.llm.gateway import LLMGateway  # noqa: E402

type AdminConnection = psycopg.AsyncConnection[DictRow]


async def find_stale_documents(conn: AdminConnection, model: str, team_id: UUID | None) -> list[dict[str, Any]]:
    """Documents with at least one chunk that needs (re-)embedding, with counts."""
    cur = await conn.execute(
        f"""
        select d.id, d.title, d.team_id, d.chunk_count,
               count(*) filter (where c.embedding is null) as missing,
               count(*) filter (where c.embedding is not null) as other_model
        from public.chunks c join public.documents d on d.id = c.document_id
        where {STALE_CHUNK_SQL}
          and d.status = 'ready'
          and (%(team_id)s::uuid is null or d.team_id = %(team_id)s)
        group by d.id
        order by d.created_at
        """,
        {"model": model, "team_id": team_id},
    )
    return await cur.fetchall()


async def run(team_id: UUID | None, dry_run: bool) -> None:
    settings = get_settings()
    model = settings.gemini_embedding_model
    async with await psycopg.AsyncConnection.connect(settings.database_url, row_factory=dict_row) as conn:
        await conn.set_autocommit(True)  # each `connect()` below opens its own transaction
        stale = await find_stale_documents(conn, model, team_id)
        print(f"Current model: {model}. Documents needing embeddings: {len(stale)}")
        for doc in stale:
            print(f"  {doc['title']} ({doc['id']}): {doc['missing']} missing, {doc['other_model']} from another model")
        if dry_run or not stale:
            print("Dry run: nothing changed." if dry_run else "Nothing to do.")
            return

        @asynccontextmanager
        async def connect() -> AsyncIterator[AdminConnection]:
            async with conn.transaction():
                yield conn

        gateway = LLMGateway.from_settings(settings)
        try:
            for doc in stale:
                result = await embed_document(doc["id"], connect, gateway)
                if result is not None and result.error is not None:
                    print(f"Stopped at '{doc['title']}': {result.error}. Run again later to continue.")
                    break
                print(f"  done: {doc['title']} (+{result.embedded if result else 0} vectors)")
        finally:
            await gateway.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--team-id", type=UUID, default=None, help="only this team (default: all documents)")
    parser.add_argument("--dry-run", action="store_true", help="only list what would be re-embedded")
    args = parser.parse_args()
    asyncio.run(run(args.team_id, args.dry_run))


if __name__ == "__main__":
    main()
