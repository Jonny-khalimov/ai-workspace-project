"""Synthetic usage for the admin dashboard, so the demo looks alive (Step 13, used again in Step 15).

    uv run python -m scripts.seed_demo_metrics              # the demo org (created if missing), 30 days
    uv run python -m scripts.seed_demo_metrics --days 14 --seed 7
    uv run python -m scripts.seed_demo_metrics --delete     # remove ONLY the synthetic rows again
    uv run python -m scripts.seed_demo_metrics --org <uuid> # another org: only when you say so explicitly

What it writes for the org: conversations, user + assistant messages (statuses, latencies, stage
timings, feedback, Korean "not found" questions with different wordings) and llm_calls rows (models,
fallbacks, rate limits, costs) that match each answer's request_id. Every message and llm_calls row
carries metadata {"synthetic": true}; --delete removes exactly those (and the conversations that
hold them). Quota counters (llm_quota_usage) are never touched: they count REAL calls.

Safety: local Supabase only. Without --org it never touches any organization except the demo org,
identified by its name AND its admin's email. The demo admin's password goes into the gitignored
file demo-data/local-demo-admin.md (never printed).
"""

import argparse
import random
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
import psycopg
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from app.config import Settings, get_settings
from core.llm.pricing import estimate_cost_usd
from core.observability.usage import UsageRecord, summarize_usage

DEMO_ORG_NAME = "[DEMO] (주)한빛테크"
DEMO_ADMIN_EMAIL = "demo-admin@example.com"
DEMO_MEMBERS = [("demo-member-1@example.com", "김지은"), ("demo-member-2@example.com", "이준호"),
                ("demo-member-3@example.com", "박서연"), ("demo-member-4@example.com", "최민수")]
CREDENTIALS_FILE = Path(__file__).resolve().parents[2] / "demo-data" / "local-demo-admin.md"
KST = ZoneInfo("Asia/Seoul")
SYNTHETIC = {"synthetic": True}

ANSWERED = [
    "연차 휴가는 1년에 며칠인가요?", "재택근무 신청 절차를 알려주세요", "출장비 정산 기한이 언제까지인가요?",
    "경비 처리 규정 제5조 내용이 뭐야?", "신입사원 온보딩 첫 주 일정은?", "보안 서약서는 언제 제출하나요?",
    "법인카드 사용 한도는 얼마인가요?", "육아휴직 기간과 급여는 어떻게 되나요?", "VPN 접속 방법 알려줘",
    "복리후생 포인트 사용처는?", "정보보안 위반 시 징계 기준은?", "취업규칙에서 지각 처리 기준이 뭐예요?",
    "2026년 취업규칙 개정 사항 요약해줘", "회의실 예약은 어떻게 하나요?", "퇴직금 중간정산 조건은?",
]
# Unanswered topics, each with several wordings (shows the grouping on the dashboard).
NOT_FOUND = [
    ["주차 지원금은 얼마인가요?", "주차 지원금 얼마예요", "주차지원금 얼마나 나와요?"],
    ["사내 동호회 지원 규정이 있나요?", "동호회 지원 규정 있어요?", "사내 동호회 지원은?"],
    ["건강검진 병원 목록 알려줘", "건강검진 병원 목록은?", "건강 검진 병원 목록 좀"],
    ["자기계발비 신청 방법", "자기계발비는 어떻게 신청해요?"],
    ["통근버스 노선 시간표", "통근버스 시간표 알려주세요"],
    ["010-1234-5678 번호 담당자가 누구야?"],  # PII: must come back masked
]
DOWN_COMMENTS = ["출처 조항이 틀렸어요", "너무 길어요", "2025년 규정 기준으로 답했어요", None, "질문과 상관없는 답변"]
STAGES = ("understand", "search_keyword", "search_vector", "search_rerank", "first_token", "generate")


@dataclass
class Org:
    org_id: UUID
    team_id: UUID
    users: list[UUID]


def is_local(settings: Settings) -> bool:
    return all(any(h in url for h in ("127.0.0.1", "localhost")) for url in (settings.supabase_url, settings.database_url))


# --- demo organization ----------------------------------------------------------------------


def signup(settings: Settings, email: str, password: str, name: str, company: str) -> UUID:
    res = httpx.post(
        f"{settings.supabase_url}/auth/v1/signup", headers={"apikey": settings.supabase_publishable_key},
        json={"email": email, "password": password, "data": {"full_name": name, "company_name": company}}, timeout=30,
    )
    if res.status_code >= 400:
        raise SystemExit(f"Signup of {email} failed (HTTP {res.status_code}): {res.text[:200]}")
    return UUID(res.json()["user"]["id"])


def ensure_demo_org(conn: psycopg.Connection[DictRow], settings: Settings) -> Org:
    row = conn.execute(
        "select p.org_id from public.profiles p join auth.users u on u.id = p.id "
        "join public.organizations o on o.id = p.org_id where u.email = %s and o.name = %s",
        (DEMO_ADMIN_EMAIL, DEMO_ORG_NAME),
    ).fetchone()
    if row is None:
        password = secrets.token_urlsafe(12) + "a1"
        signup(settings, DEMO_ADMIN_EMAIL, password, "데모 관리자", DEMO_ORG_NAME)
        CREDENTIALS_FILE.parent.mkdir(exist_ok=True)
        CREDENTIALS_FILE.write_text(
            "# Demo admin (local Supabase only, created by scripts/seed_demo_metrics.py; gitignored)\n\n"
            f"- Email: {DEMO_ADMIN_EMAIL}\n- Password: {password}\n- Company: {DEMO_ORG_NAME}\n"
            "- Dashboard: http://localhost:3000/workspace/admin\n",
            encoding="utf-8",
        )
        print(f"Created the demo org and its admin (login in {CREDENTIALS_FILE.relative_to(CREDENTIALS_FILE.parents[1])})")
        row = conn.execute(
            "select p.org_id from public.profiles p join auth.users u on u.id = p.id where u.email = %s",
            (DEMO_ADMIN_EMAIL,),
        ).fetchone()
        assert row is not None
    org_id = row["org_id"]
    team = conn.execute("select id from public.teams where org_id = %s and name = 'General'", (org_id,)).fetchone()
    assert team is not None
    # Demo members (so "active users" means something). A signup creates its own org: move the
    # profile into the demo org and drop the empty org it got.
    for email, name in DEMO_MEMBERS:
        if conn.execute("select 1 from auth.users where email = %s", (email,)).fetchone():
            continue
        user_id = signup(settings, email, secrets.token_urlsafe(16) + "a1", name, "temp")
        old = conn.execute("select org_id from public.profiles where id = %s", (user_id,)).fetchone()
        assert old is not None
        conn.execute("delete from public.team_members where user_id = %s", (user_id,))
        conn.execute("update public.profiles set org_id = %s, role = 'member' where id = %s", (org_id, user_id))
        conn.execute("insert into public.team_members (team_id, user_id) values (%s, %s)", (team["id"], user_id))
        conn.execute("delete from public.organizations where id = %s", (old["org_id"],))
    users = [r["id"] for r in conn.execute("select id from public.profiles where org_id = %s", (org_id,)).fetchall()]
    return Org(org_id=org_id, team_id=team["id"], users=users)


def explicit_org(conn: psycopg.Connection[DictRow], org_id: UUID) -> Org:
    team = conn.execute(
        "select id from public.teams where org_id = %s order by (name = 'General') desc, created_at limit 1", (org_id,)
    ).fetchone()
    if team is None:
        raise SystemExit(f"Organization {org_id} not found.")
    users = [r["id"] for r in conn.execute("select id from public.profiles where org_id = %s", (org_id,)).fetchall()]
    return Org(org_id=org_id, team_id=team["id"], users=users)


# --- generation -----------------------------------------------------------------------------


@dataclass
class Rows:
    conversations: list[dict[str, Any]]
    messages: list[dict[str, Any]]
    calls: list[dict[str, Any]]


def call(task: str, provider: str, model: str, at: datetime, request_id: str, org: Org, user: UUID,
         conv: UUID | None, msg: UUID | None, *, status: str = "ok", attempt: int = 1, fallback: bool = False,
         tokens_in: int = 0, tokens_out: int = 0, latency_ms: int = 0) -> UsageRecord:
    cost = estimate_cost_usd(model, tokens_in, tokens_out) if status in ("ok", "stopped") else 0.0
    return UsageRecord(
        task=task, provider=provider, model=model, status=status, attempt=attempt, fallback_used=fallback,
        tokens_in=tokens_in, tokens_out=tokens_out, latency_ms=latency_ms, estimated_cost_usd=cost,
        request_id=request_id, org_id=org.org_id, team_id=org.team_id, user_id=user,
        conversation_id=conv, message_id=msg, created_at=at, metadata=dict(SYNTHETIC),
    )


def questions_on(day: date, first_day: date, rng: random.Random) -> int:
    weekend = day.weekday() >= 5
    growth = 1 + 0.02 * (day - first_day).days  # the product is growing
    base = rng.randint(2, 6) if weekend else rng.randint(14, 30)
    return int(base * growth)


def generate(org: Org, days: int, rng: random.Random, today: date) -> Rows:
    rows = Rows([], [], [])
    first_day = today - timedelta(days=days - 1)
    for offset in range(days):
        day = first_day + timedelta(days=offset)
        n = questions_on(day, first_day, rng)
        conv_id: UUID | None = None
        conv_left = 0
        user = rng.choice(org.users)
        for _ in range(n):
            at = datetime.combine(day, time(rng.randint(9, 18), rng.randint(0, 59), rng.randint(0, 59)), KST)
            if at > datetime.now(UTC):
                at = datetime.now(UTC) - timedelta(minutes=rng.randint(5, 600))
            if conv_left == 0:
                conv_id, conv_left, user = uuid.uuid4(), rng.randint(1, 4), rng.choice(org.users)
            conv_left -= 1
            assert conv_id is not None
            rows.messages.extend(one_turn(rows, org, user, conv_id, at, rng))
        # Document indexing + guard scans of the day (system work, no conversation).
        for _ in range(rng.randint(0, 3)):
            at = datetime.combine(day, time(rng.randint(9, 18), rng.randint(0, 59)), KST)
            rid = f"demo-{uuid.uuid4().hex[:24]}"
            chunks = rng.randint(20, 120)
            rows.calls.append(_row(call("embed", "gemini", "gemini-embedding-001", at, rid, org, user, None, None,
                                        tokens_in=chunks * 180, latency_ms=rng.randint(800, 4000))))
            rows.calls.append(_row(call("guard", "groq", "meta-llama/llama-prompt-guard-2-86m", at, rid, org, user,
                                        None, None, tokens_in=chunks * 150, latency_ms=rng.randint(300, 1500))))
    return rows


def _row(rec: UsageRecord) -> dict[str, Any]:
    return {**rec.__dict__, "metadata": Jsonb(rec.metadata)}


def one_turn(rows: Rows, org: Org, user: UUID, conv: UUID, at: datetime, rng: random.Random) -> list[dict[str, Any]]:
    roll = rng.random()
    status = "complete" if roll < 0.80 else "not_found" if roll < 0.93 else "stopped" if roll < 0.97 else "error"
    cache_hit = status == "complete" and rng.random() < 0.18
    if status == "not_found":
        question = rng.choice(rng.choice(NOT_FOUND))
    else:
        question = rng.choice(ANSWERED)
    if not any(c["id"] == conv for c in rows.conversations[-5:]):
        rows.conversations.append({"id": conv, "org_id": org.org_id, "user_id": user, "title": question[:40],
                                   "created_at": at, "updated_at": at})
    msg_id, rid = uuid.uuid4(), f"demo-{uuid.uuid4().hex[:24]}"
    t = at
    calls: list[UsageRecord] = []
    timings: dict[str, int] = {"understand": rng.randint(150, 900)}
    calls.append(call("embed", "gemini", "gemini-embedding-001", t, rid, org, user, conv, msg_id,
                      tokens_in=rng.randint(15, 40), latency_ms=rng.randint(120, 400)))
    if rng.random() < 0.5:  # query rewrite (skipped for specific questions)
        calls.append(call("fast", "groq", "qwen/qwen3.8-27b", t, rid, org, user, conv, msg_id,
                          tokens_in=rng.randint(150, 400), tokens_out=rng.randint(15, 40), latency_ms=rng.randint(200, 700)))
    model, provider = "gemini-3.8-flash", "gemini"
    if cache_hit:
        timings["cache_lookup"] = rng.randint(20, 80)
        model = rng.choice(["gemini-3.8-flash", "openai/gpt-oss-120b"])
        provider = "groq" if model.startswith("openai") else "gemini"
    else:
        timings |= {"search_keyword": rng.randint(20, 90), "search_vector": rng.randint(30, 140),
                    "search_rerank": rng.randint(700, 3500)}
        calls.append(call("rerank", "gemini", "gemini-3.5-flash-lite", t, rid, org, user, conv, msg_id,
                          tokens_in=rng.randint(2500, 4500), tokens_out=rng.randint(80, 160),
                          latency_ms=timings["search_rerank"]))
    if status in ("complete", "stopped") and not cache_hit:
        first = rng.randint(500, 2500)
        generate_ms = int(rng.lognormvariate(8.1, 0.45)) if status == "complete" else rng.randint(800, 2500)
        timings |= {"first_token": first, "generate": generate_ms}
        tokens_in, tokens_out = rng.randint(1800, 4200), rng.randint(150, 700)
        if status == "stopped":
            tokens_out = rng.randint(20, 150)
        if rng.random() < 0.15:  # Gemini flash out of quota -> 429 -> Groq answers
            calls.append(call("answer", "gemini", "gemini-3.8-flash", t, rid, org, user, conv, msg_id,
                              status="rate_limited", latency_ms=rng.randint(150, 500)))
            model, provider = "openai/gpt-oss-120b", "groq"
            calls.append(call("answer", provider, model, t, rid, org, user, conv, msg_id, attempt=2, fallback=True,
                              status="stopped" if status == "stopped" else "ok", tokens_in=tokens_in,
                              tokens_out=tokens_out, latency_ms=first + generate_ms))
        else:
            calls.append(call("answer", provider, model, t, rid, org, user, conv, msg_id,
                              status="stopped" if status == "stopped" else "ok", tokens_in=tokens_in,
                              tokens_out=tokens_out, latency_ms=first + generate_ms))
    if status == "error":
        calls.append(call("answer", "gemini", "gemini-3.8-flash", t, rid, org, user, conv, msg_id,
                          status="timeout", latency_ms=15000))
        calls.append(call("answer", "groq", "openai/gpt-oss-120b", t, rid, org, user, conv, msg_id,
                          status="error", attempt=2, fallback=True, latency_ms=rng.randint(300, 900)))
    total = sum(timings.values()) + rng.randint(50, 200)
    if cache_hit:
        total = rng.randint(350, 900)
    timings["total"] = total
    usage = summarize_usage(calls)
    rows.calls.extend(_row(c) for c in calls)

    feedback = comment = None
    if status in ("complete", "not_found") and rng.random() < 0.3:
        feedback = 1 if rng.random() < 0.8 else -1
        comment = rng.choice(DOWN_COMMENTS) if feedback == -1 else None
    answer = {
        "complete": "관련 규정에 따르면 다음과 같습니다. 근속 연수에 따라 15일부터 시작해 2년마다 1일씩 늘어납니다 [1].",
        "not_found": "업로드된 문서에서 이 질문에 대한 내용을 찾지 못했습니다.",
        "stopped": "관련 규정에 따르면",
        "error": "답변을 만드는 중 오류가 발생했습니다. 다시 시도해 주세요.",
    }[status]
    answered_at = at + timedelta(milliseconds=total)
    return [
        {"id": uuid.uuid4(), "conversation_id": conv, "role": "user", "content": question, "created_at": at,
         "status": "complete", "model": None, "provider": None, "tokens_in": None, "tokens_out": None,
         "latency_ms": None, "cost_usd": None, "cache_hit": False, "feedback": None, "feedback_comment": None,
         "metadata": Jsonb(dict(SYNTHETIC))},
        {"id": msg_id, "conversation_id": conv, "role": "assistant", "content": answer, "created_at": answered_at,
         "status": status, "model": model if status != "not_found" else None,
         "provider": provider if status != "not_found" else None,
         "tokens_in": usage.tokens_in, "tokens_out": usage.tokens_out, "latency_ms": total,
         "cost_usd": round(usage.cost_usd, 6), "cache_hit": cache_hit, "feedback": feedback,
         "feedback_comment": comment,
         "metadata": Jsonb({**SYNTHETIC, "status": status, "timings_ms": timings, "request_id": rid,
                            "team_ids": [str(org.team_id)], "usage": usage.as_dict(), "cache_hit": cache_hit})},
    ]


# --- write / delete -------------------------------------------------------------------------

INSERT_CONVERSATION = """insert into public.conversations (id, org_id, user_id, title, created_at, updated_at)
values (%(id)s, %(org_id)s, %(user_id)s, %(title)s, %(created_at)s, %(updated_at)s)"""
INSERT_MESSAGE = """insert into public.messages (id, conversation_id, role, content, created_at, status, model,
  provider, tokens_in, tokens_out, latency_ms, cost_usd, cache_hit, feedback, feedback_comment, metadata)
values (%(id)s, %(conversation_id)s, %(role)s, %(content)s, %(created_at)s, %(status)s, %(model)s, %(provider)s,
  %(tokens_in)s, %(tokens_out)s, %(latency_ms)s, %(cost_usd)s, %(cache_hit)s, %(feedback)s, %(feedback_comment)s,
  %(metadata)s)"""
INSERT_CALL = """insert into public.llm_calls (created_at, request_id, org_id, team_id, user_id, task, provider, model,
  status, fallback_used, attempt, tokens_in, tokens_out, latency_ms, estimated_cost_usd, conversation_id,
  message_id, document_id, metadata)
values (%(created_at)s, %(request_id)s, %(org_id)s, %(team_id)s, %(user_id)s, %(task)s, %(provider)s, %(model)s,
  %(status)s, %(fallback_used)s, %(attempt)s, %(tokens_in)s, %(tokens_out)s, %(latency_ms)s, %(estimated_cost_usd)s,
  %(conversation_id)s, %(message_id)s, %(document_id)s, %(metadata)s)"""


def write(conn: psycopg.Connection[DictRow], rows: Rows) -> None:
    last: dict[UUID, datetime] = {}
    for m in rows.messages:
        last[m["conversation_id"]] = max(last.get(m["conversation_id"], m["created_at"]), m["created_at"])
    for c in rows.conversations:
        c["updated_at"] = last.get(c["id"], c["created_at"])
    with conn.transaction(), conn.cursor() as cur:
        # Triggers off for this transaction only: keep the historical timestamps (the "touch
        # conversation" and "updated_at" triggers would set them to now()).
        cur.execute("set local session_replication_role = replica")
        cur.executemany(INSERT_CONVERSATION, rows.conversations)
        cur.executemany(INSERT_MESSAGE, rows.messages)
        cur.executemany(INSERT_CALL, rows.calls)


def delete(conn: psycopg.Connection[DictRow], org_id: UUID) -> dict[str, int]:
    with conn.transaction():
        calls = conn.execute(
            "delete from public.llm_calls where org_id = %s and metadata ->> 'synthetic' = 'true'", (org_id,)
        ).rowcount
        conversations = conn.execute(
            "delete from public.conversations c where c.org_id = %s and exists (select 1 from public.messages m "
            "where m.conversation_id = c.id and m.metadata ->> 'synthetic' = 'true')", (org_id,)
        ).rowcount
    return {"llm_calls": calls, "conversations": conversations}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--org", type=UUID, help="seed THIS organization instead of the demo org (explicit only)")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--seed", type=int, default=13, help="random seed (same seed = same data)")
    parser.add_argument("--delete", action="store_true", help="delete the synthetic rows instead of adding them")
    args = parser.parse_args()
    settings = get_settings()
    if not is_local(settings):
        raise SystemExit("seed_demo_metrics only runs against the LOCAL Supabase stack.")
    if not 1 <= args.days <= 90:
        raise SystemExit("--days must be between 1 and 90.")

    with psycopg.connect(settings.database_url, row_factory=dict_row, autocommit=True) as conn:
        org = explicit_org(conn, args.org) if args.org else ensure_demo_org(conn, settings)
        if args.delete:
            counts = delete(conn, org.org_id)
            print(f"Deleted synthetic data of org {org.org_id}: {counts}")
            return
        existing = conn.execute(
            "select count(*) as n from public.llm_calls where org_id = %s and metadata ->> 'synthetic' = 'true'",
            (org.org_id,),
        ).fetchone()
        if existing and existing["n"]:
            raise SystemExit(f"Org {org.org_id} already has {existing['n']} synthetic llm_calls rows. "
                             "Run with --delete first (keeps the numbers predictable).")
        today = datetime.now(UTC).astimezone(KST).date()
        rows = generate(org, args.days, random.Random(args.seed), today)  # noqa: S311 (synthetic data, not security)
        write(conn, rows)
        answers = sum(1 for m in rows.messages if m["role"] == "assistant")
        print(f"Seeded org {org.org_id}: {len(rows.conversations)} conversations, {answers} answers, "
              f"{len(rows.calls)} llm_calls rows over {args.days} days (all marked synthetic).")


if __name__ == "__main__":
    main()
