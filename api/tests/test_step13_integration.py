"""Step 13 against the local Supabase stack: llm_calls permissions and retention, persistent quota
counters shared by two gateways, the admin dashboard API numbers, and the seed script's delete.

Run with:  uv run pytest -m integration   (needs `supabase start`)
"""

import asyncio
import math
import random
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from app.admin_metrics.analytics import DASHBOARD_TZ, today_kst
from app.config import get_settings
from app.main import app
from core.db import create_pool, service_connection
from core.llm.quota import PgQuota
from core.llm.types import ChatMessage
from scripts.seed_demo_metrics import Org, delete, generate, write
from tests.conftest import SignedUpUser
from tests.llm.fakes import SPEC, FakeProvider, make_gateway, ref
from tests.test_documents_integration import auth, team_of
from tests.test_search_integration import org_of
from tests.test_step9_integration import as_user, create_invite, detail_code

pytestmark = pytest.mark.integration
settings = get_settings()
SignUp = Callable[..., SignedUpUser]
Db = psycopg.Connection[DictRow]
DAY = date(2026, 12, 6)  # the fake gateway's quota day
MESSAGES = [ChatMessage(role="user", content="안녕하세요")]


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def admin_and_member(client: TestClient, sign_up: SignUp, admin_db: Db, company: str) -> tuple[SignedUpUser, SignedUpUser, UUID]:
    admin = sign_up(company)
    team = team_of(admin_db, admin)
    _, token = create_invite(client, admin, [team])
    member = sign_up("ignored", invite_token=token)
    return admin, member, org_of(admin_db, team)


def add_call(admin_db: Db, org: UUID, request_id: str, created_at: datetime | None = None) -> None:
    admin_db.execute(
        "insert into public.llm_calls (created_at, request_id, org_id, task, provider, model, status) "
        "values (coalesce(%s, now()), %s, %s, 'answer', 'gemini', 'gemini-3.8-flash', 'ok')",
        (created_at, request_id, org),
    )


# --- 1. llm_calls: only admins read, nobody writes through the API ----------------------------


def test_only_the_orgs_admins_read_llm_calls_and_nobody_writes_them(
    client: TestClient, sign_up: SignUp, admin_db: Db
) -> None:
    admin, member, org = admin_and_member(client, sign_up, admin_db, "Usage RLS Corp")
    other_admin = sign_up("Other Usage Corp")
    rid = f"test-{uuid4().hex}"
    add_call(admin_db, org, rid)

    select = "select request_id from public.llm_calls where request_id = %s"
    assert [r["request_id"] for r in as_user(admin_db, admin, select, (rid,))] == [rid]
    assert as_user(admin_db, member, select, (rid,)) == []
    assert as_user(admin_db, other_admin, select, (rid,)) == []

    for user in (admin, member):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_user(admin_db, user, "insert into public.llm_calls (request_id, org_id, task, provider, model, status) "
                                    "values ('x', %s, 'answer', 'p', 'm', 'ok')", (org,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_user(admin_db, user, "delete from public.llm_calls where request_id = %s", (rid,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_user(admin_db, user, "select * from public.llm_quota_usage")


def test_llm_calls_retention_deletes_only_old_rows_of_my_org(
    client: TestClient, sign_up: SignUp, admin_db: Db
) -> None:
    admin, member, org = admin_and_member(client, sign_up, admin_db, "Retention Usage Corp")
    other = sign_up("Other Retention Corp")
    other_org = org_of(admin_db, team_of(admin_db, other))
    old = datetime.now(DASHBOARD_TZ) - timedelta(days=100)
    add_call(admin_db, org, "old-mine", old)
    add_call(admin_db, org, "new-mine")
    add_call(admin_db, other_org, "old-theirs", old)

    with pytest.raises(psycopg.errors.InsufficientPrivilege):  # members can't purge
        as_user(admin_db, member, "select public.purge_old_llm_calls(90)")
    assert as_user(admin_db, admin, "select public.purge_old_llm_calls(90) as n") == [{"n": 1}]
    left = admin_db.execute(
        "select request_id from public.llm_calls where org_id in (%s, %s) order by request_id", (org, other_org)
    ).fetchall()
    assert [r["request_id"] for r in left] == ["new-mine", "old-theirs"]


# --- 2. persistent quota counters ------------------------------------------------------------


@pytest.mark.anyio
async def test_llm_quota_add_is_atomic_under_concurrency(admin_db: Db) -> None:
    provider = f"test-{uuid4().hex[:8]}"
    pool = create_pool(settings.database_url)
    await pool.open(wait=True, timeout=10)

    async def hit() -> None:
        async with service_connection(pool) as conn:
            await conn.execute("select * from public.llm_quota_add(%s, 'm', %s, 1, 10)", (provider, DAY))

    try:
        await asyncio.gather(*(hit() for _ in range(40)))
    finally:
        await pool.close()
        row = admin_db.execute(
            "delete from public.llm_quota_usage where provider = %s returning requests, tokens", (provider,)
        ).fetchone()
    assert row == {"requests": 40, "tokens": 400}  # never lost updates, however the calls interleave


@pytest.mark.anyio
async def test_two_gateways_share_one_daily_quota_and_it_survives_a_restart(admin_db: Db) -> None:
    capped_name, spare_name = f"test-{uuid4().hex[:8]}", f"test-{uuid4().hex[:8]}"
    capped = ref(capped_name, "m1", SPEC.__class__(max_context_tokens=1000, requests_per_day=10))
    spare = ref(spare_name, "m2")

    def gateway_process() -> tuple[object, PgQuota]:
        providers = {capped_name: FakeProvider(capped_name), spare_name: FakeProvider(spare_name)}
        gateway, _ = make_gateway(providers, [capped, spare])  # type: ignore[arg-type]
        quota = PgQuota(pool, cache_ttl_s=0, background=False)
        gateway.quota = quota
        return gateway, quota

    pool = create_pool(settings.database_url)
    await pool.open(wait=True, timeout=10)
    try:
        gw1, q1 = gateway_process()
        gw2, q2 = gateway_process()
        models = [(await gw1.generate(MESSAGES)).model for _ in range(5)]  # type: ignore[attr-defined]
        await q1.sync_all()
        # The second "process" sees the first one's 5 requests: 4 more fit under 95% of 10.
        models += [(await gw2.generate(MESSAGES)).model for _ in range(5)]  # type: ignore[attr-defined]
        await q2.sync_all()
        assert models == ["m1"] * 9 + ["m2"]

        restarted = PgQuota(pool, cache_ttl_s=0, background=False)  # a fresh process after a restart
        await restarted.refresh(capped_name, "m1", DAY)
        assert restarted.usage(capped_name, "m1", DAY).requests == 9
    finally:
        await pool.close()
        admin_db.execute("delete from public.llm_quota_usage where provider in (%s, %s)", (capped_name, spare_name))


# --- 3. admin dashboard API ------------------------------------------------------------------


def percentile_cont(values: list[float], q: float) -> float:
    s = sorted(values)
    pos = q * (len(s) - 1)
    low, high = math.floor(pos), math.ceil(pos)
    return s[low] + (s[high] - s[low]) * (pos - low)


def test_dashboard_numbers_match_the_seeded_rows_and_members_are_refused(
    client: TestClient, sign_up: SignUp, admin_db: Db
) -> None:
    admin, member, org_id = admin_and_member(client, sign_up, admin_db, "Dashboard Corp")
    org = Org(org_id=org_id, team_id=team_of(admin_db, admin), users=[admin.user_id, member.user_id])
    today = today_kst()
    rows = generate(org, 7, random.Random(13), today)  # noqa: S311  (test data, not crypto)
    write(admin_db, rows)

    first = today - timedelta(days=6)
    params = {"from": first.isoformat(), "to": today.isoformat()}

    def in_range(at: datetime) -> bool:
        return first <= at.astimezone(DASHBOARD_TZ).date() <= today

    answers = [m for m in rows.messages if m["role"] == "assistant" and in_range(m["created_at"])]
    finished = [float(m["latency_ms"]) for m in answers if m["status"] in ("complete", "not_found")]
    cost = sum(c["estimated_cost_usd"] for c in rows.calls if in_range(c["created_at"]))

    res = client.get("/admin/metrics/overview", params=params, headers=auth(admin))
    assert res.status_code == 200, res.text
    kpis = res.json()["kpis"]
    assert kpis["questions"] == len(answers)
    assert kpis["status"]["not_found"] == sum(m["status"] == "not_found" for m in answers)
    assert kpis["cache_hit_rate"] == pytest.approx(sum(bool(m["cache_hit"]) for m in answers) / len(answers), abs=1e-3)
    assert kpis["p50_latency_ms"] == round(percentile_cont(finished, 0.5))
    assert kpis["p95_latency_ms"] == round(percentile_cont(finished, 0.95))
    assert kpis["estimated_cost_usd"] == pytest.approx(cost, abs=1e-5)

    series = client.get("/admin/metrics/timeseries", params=params, headers=auth(admin)).json()
    assert len(series["points"]) == 7  # missing days are filled with zeros
    assert sum(p["questions"] for p in series["points"]) == len(answers)

    unanswered = client.get("/admin/metrics/unanswered", params=params, headers=auth(admin)).json()
    assert unanswered["total_not_found"] == kpis["status"]["not_found"]
    shown = " ".join(g["question"] + " ".join(g["examples"]) for g in unanswered["groups"])
    assert "010-1234-5678" not in shown  # PII masked even for admins

    too_long = {"from": (today - timedelta(days=120)).isoformat(), "to": today.isoformat()}
    res = client.get("/admin/metrics/overview", params=too_long, headers=auth(admin))
    assert res.status_code == 422 and detail_code(res) == "invalid_range"

    for path in ("overview", "timeseries", "models", "quota", "unanswered", "feedback", "slow", "documents"):
        res = client.get(f"/admin/metrics/{path}", params=params, headers=auth(member))
        assert res.status_code == 403 and detail_code(res) == "not_admin", path

    # The seed script's --delete removes only synthetic rows.
    add_call(admin_db, org_id, "real-call")
    deleted = delete(admin_db, org_id)
    assert deleted == {"llm_calls": len(rows.calls), "conversations": len(rows.conversations)}
    left = admin_db.execute("select request_id from public.llm_calls where org_id = %s", (org_id,)).fetchall()
    assert [r["request_id"] for r in left] == ["real-call"]
