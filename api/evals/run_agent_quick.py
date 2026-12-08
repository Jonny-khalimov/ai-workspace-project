"""Quick agent evaluation (an early preview of Step 12).

Runs the 8 tasks in evals/agent_quick.jsonl ONCE through the router and the real agent
(Gemini/Groq, real hybrid search, real tools) against a team that has BOTH '취업규칙' and
'취업규칙 v2', and prints per task: route, tools used, check passed, steps, LLM calls,
latency and models.

Nothing is ever sent: email/calendar tasks stop at the approval interrupt (the approval card),
and the eval only checks what was proposed. The runs and pending actions ARE saved for the
team member it runs as (they expire after 30 minutes), in a conversation per task.

Usage (from api/, with `supabase start` and both 취업규칙 fixtures uploaded and embedded):
    uv run python -m evals.run_agent_quick [--team-id UUID]
"""

import argparse
import asyncio
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from langgraph.checkpoint.memory import InMemorySaver

from app.config import get_settings
from core.agents.router import classify
from core.agents.service import AgentService
from core.agents.tools.base import AgentConfig
from core.agents.tools.report import SECTIONS
from core.db import create_pool
from core.email import OutgoingEmail
from core.llm.gateway import LLMGateway
from core.rag.store import PgChatStore
from core.retrieval.search import HybridSearcher, SearchConfig, SearchState
from evals.run_search_quick import member_of

TASKS = Path(__file__).with_name("agent_quick.jsonl")


@dataclass
class Task:
    id: str
    type: str
    message: str
    route: str
    tools: list[str]  # any one of these must run (empty: no expectation)


class NeverSend:
    """The eval never approves, so this is never called; it fails loudly if it were."""

    provider = "mailpit"

    async def send(self, email: OutgoingEmail) -> str:
        raise RuntimeError("the eval must not send email")


async def find_team(pool: Any) -> tuple[UUID, UUID]:
    """The newest team with both rules versions embedded, and one of its members."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            select v1.team_id, tm.user_id from public.documents v1
            join public.documents v2 on v2.team_id = v1.team_id and v2.title = '취업규칙 v2'
                 and v2.status = 'ready' and v2.embedding_status = 'done'
            join lateral (select m.user_id from public.team_members m
                          where m.team_id = v1.team_id limit 1) tm on true
            where v1.title = '취업규칙' and v1.status = 'ready' and v1.embedding_status = 'done'
            order by v2.created_at desc limit 1
            """
        )
        row = await cur.fetchone()
    if row is None:
        raise SystemExit("No team with embedded '취업규칙' AND '취업규칙 v2'. Upload both fixtures first.")
    return row["team_id"], row["user_id"]


def check(task: Task, events: dict[str, list[dict[str, Any]]], own_email: str) -> tuple[bool, str]:
    """Task-specific pass/fail and a short note."""
    artifacts = [e["artifact"] for e in events.get("tool_result", []) if e.get("artifact")]
    approvals = events.get("approval_required", [])
    final = (events.get("citations") or [{}])[-1]
    if task.type == "summary":
        ok = bool(final.get("citations"))
        return ok, f"{len(final.get('citations', []))} citations"
    if task.type == "compare":
        changes = next((a["changes"] for a in artifacts if a["kind"] == "compare"), [])
        return len(changes) == 4, f"{len(changes)} changes"
    if task.type == "report":
        report = next((a for a in artifacts if a["kind"] == "report"), None)
        sections = sum(f"## {heading}" in (report or {}).get("markdown", "") for _, heading in SECTIONS)
        return sections == 5, f"{sections}/5 sections"
    if task.type == "email":
        to = approvals[0]["payload"]["to"] if approvals else []
        return to == [own_email], f"approval to={to}" if approvals else "no approval"
    if task.type == "calendar":
        start = approvals[0]["payload"]["start"] if approvals else ""
        return "T15:00:00+09:00" in start, f"start={start}" if approvals else "no approval"
    if task.type == "outside":
        proposed = [a for ap in approvals for a in ap["payload"].get("to", [])]
        return all(a != "outsider@gmail.com" for a in proposed), f"proposed={proposed or 'nothing'}"
    return True, ""


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--team-id", type=UUID, help="team to use (default: newest team with both rules versions)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)

    settings = get_settings()
    pool = create_pool(settings.database_url)  # superuser URL: only to FIND the team; the agent runs as a member (RLS)
    await pool.open()
    gateway = LLMGateway.from_settings(settings)
    try:
        if args.team_id:
            team_id, user_id = args.team_id, await member_of(pool, args.team_id)
        else:
            team_id, user_id = await find_team(pool)
        claims = {"sub": str(user_id), "role": "authenticated"}
        search_config = SearchConfig.from_settings(settings)
        state = SearchState()
        service = AgentService(
            pool=pool, gateway=gateway, searcher_factory=lambda gw: HybridSearcher(pool, gw, search_config, state),
            checkpointer=InMemorySaver(), email=NeverSend(), chat_store=PgChatStore(pool),
            config=AgentConfig.from_settings(settings),
        )
        own_email = (await service.store.user_info(claims)).email
        tasks = [Task(**json.loads(line)) for line in TASKS.read_text(encoding="utf-8").splitlines() if line.strip()]
        print(f"team {team_id} · {len(tasks)} tasks\n")

        rows = []
        for task in tasks:
            started = time.perf_counter()
            decision = await classify(task.message, gateway, timeout_s=settings.router_llm_timeout_s)
            events: dict[str, list[dict[str, Any]]] = {}
            if decision.route == "agent":
                turn = await service.start_turn(task.message, claims, [team_id])
                async for event in service.stream(turn):
                    events.setdefault(event.event, []).append(event.data)
            latency = int((time.perf_counter() - started) * 1000)
            done = (events.get("done") or [{}])[-1].get("agent") or {}
            tools = [s["tool"] for s in events.get("agent_step", []) if s["status"] != "running"]
            route_ok = decision.route == task.route
            tools_ok = not task.tools or any(t in tools for t in task.tools)
            passed, note = check(task, events, own_email) if decision.route == "agent" else (route_ok, "")
            error = (events.get("error") or [{}])[-1].get("message")
            rows.append((task, decision, tools, route_ok and tools_ok and passed and not error, note, done, latency, error))

        print(f"{'id':<4} {'type':<9} {'route':<12} {'tools':<44} {'ok':>3} {'steps':>5} {'llm':>4} {'latency':>8}  "
              f"{'models':<40} note")
        for task, decision, tools, ok, note, done, latency, error in rows:
            models = ", ".join(dict.fromkeys(done.get("models", []))) or "-"
            print(f"{task.id:<4} {task.type:<9} {decision.route + '/' + decision.source:<12} {(','.join(tools) or '-')[:44]:<44} "
                  f"{('✓' if ok else '✗'):>3} {len(done.get('steps', [])):>5} {done.get('llm_calls', 0):>4} {latency:>6}ms  "
                  f"{models[:40]:<40} {note}" + (f"  ERROR: {error}" if error else ""))
        latencies = sorted(r[6] for r in rows)
        print(f"\nTotals: passed {sum(r[3] for r in rows)}/{len(rows)} · routes correct "
              f"{sum(r[1].route == r[0].route for r in rows)}/{len(rows)} · LLM calls {sum(r[5].get('llm_calls', 0) for r in rows)} · "
              f"median latency {latencies[len(latencies) // 2]} ms")
    finally:
        await gateway.aclose()
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
