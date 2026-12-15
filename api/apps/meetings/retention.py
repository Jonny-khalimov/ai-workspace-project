"""Audio retention: the recording goes after N days, the transcript and the minutes stay.

Two layers. The Storage policy makes a recording unreadable at the exact time. The file itself is
removed the next time its creator or an admin opens the meeting list, or when an admin runs the
retention job: deleting needs a logged-in user, because this backend has no service-role key.
"""

import logging

from core.auth import CurrentUser
from core.db import DbPool, service_connection, user_connection
from core.storage import StorageClient, StorageError

logger = logging.getLogger(__name__)
BATCH = 100


async def purge_expired_audio(pool: DbPool, storage: StorageClient, user: CurrentUser) -> int:
    """Remove the expired recordings this user may delete: their own, or (admin) the organization's.
    Returns how many. A storage problem is logged; the next run tries again."""
    async with user_connection(pool, user.claims) as conn:
        cur = await conn.execute("select org_id, role from public.profiles where id = auth.uid()")
        me = await cur.fetchone()
    if me is None:
        return 0
    # Backend rights: an admin may remove an expired PRIVATE recording, but never sees the meeting.
    async with service_connection(pool) as conn:
        cur = await conn.execute(
            "select id, audio_path from public.meetings where org_id = %s and audio_path is not null "
            "and audio_delete_after <= now() and status <> 'processing' and (created_by = %s or %s) "
            "order by audio_delete_after limit %s",
            (me["org_id"], user.user_id, me["role"] == "admin", BATCH),
        )
        rows = await cur.fetchall()
    if not rows:
        return 0
    try:
        await storage.remove([r["audio_path"] for r in rows], access_token=user.access_token)
    except StorageError as err:
        logger.warning("audio_retention_failed files=%d status=%s", len(rows), err.status_code)
        return 0
    async with service_connection(pool) as conn:
        # Storage says "ok" for files it did not delete: only forget the path of a file that is gone.
        cur = await conn.execute(
            """
            update public.meetings m set audio_path = null, audio_deleted_at = now()
            where m.id = any(%s) and not exists (
              select 1 from storage.objects o where o.bucket_id = 'meetings' and o.name = m.audio_path)
            """,
            ([r["id"] for r in rows],),
        )
    logger.info("audio_retention deleted=%d of %d", cur.rowcount, len(rows))
    return cur.rowcount
