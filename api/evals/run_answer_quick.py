"""Quick answer evaluation (an early preview of Step 12).

Runs the 12 questions in evals/answer_quick.jsonl ONCE through the real answer service
(search + answer model + semantic cache) against the 취업규칙 document in the local database,
and prints per question:
    cited the expected article?  contains the key fact?  correct refusal (no-answer questions)?
    model, latency, cache hit
plus totals. Conversations are NOT saved (an in-memory store); the semantic cache IS real,
so running the script twice shows cache hits the second time.

Usage (from api/, with `supabase start` and the 취업규칙 fixture uploaded and embedded):
    uv run python -m evals.run_answer_quick [--team-id UUID]
"""

import argparse
import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from app.config import get_settings
from core.db import create_pool
from core.llm.gateway import LLMGateway
from core.rag.cache import PgCacheBackend, SemanticCache
from core.rag.service import AnswerConfig, AnswerService
from core.rag.store import AssistantRecord
from core.retrieval.query import HistoryMessage
from core.retrieval.search import HybridSearcher, SearchConfig, SearchState
from evals.run_search_quick import find_team, is_hit, member_of

QUESTIONS = Path(__file__).with_name("answer_quick.jsonl")


@dataclass
class Question:
    id: str
    type: str
    question: str
    expected: list[str]
    fact: str
    history: list[HistoryMessage] = field(default_factory=list)


class EvalStore:
    """Conversations in memory: each question gets its own conversation with its preset history."""

    def __init__(self) -> None:
        self.history: dict[UUID, list[HistoryMessage]] = {}

    async def ensure_conversation(self, claims: dict[str, Any], conversation_id: UUID | None, title: str) -> tuple[UUID, bool]:
        if conversation_id is None:
            conversation_id = uuid4()
            self.history[conversation_id] = []
            return conversation_id, True
        return conversation_id, False

    async def load_history(self, claims: dict[str, Any], conversation_id: UUID, max_messages: int) -> list[HistoryMessage]:
        return self.history.get(conversation_id, [])[-max_messages:]

    async def add_user_message(self, claims: dict[str, Any], conversation_id: UUID, message_id: UUID, content: str) -> None:
        pass

    async def add_assistant_message(self, claims: dict[str, Any], conversation_id: UUID, record: AssistantRecord) -> None:
        pass

    async def delete_last_turn(self, claims: dict[str, Any], conversation_id: UUID) -> None:
        pass

    async def rename_conversation(self, claims: dict[str, Any], conversation_id: UUID, title: str) -> bool:
        return True


def load_questions() -> list[Question]:
    rows = [json.loads(line) for line in QUESTIONS.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [
        Question(r["id"], r["type"], r["question"], r["expected"], r["fact"],
                 [HistoryMessage(**m) for m in r.get("history", [])])
        for r in rows
    ]


def compact(text: str) -> str:
    return "".join(text.split())


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--team-id", type=UUID, help="team to ask (default: newest team with 취업규칙)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)

    settings = get_settings()
    pool = create_pool(settings.database_url)  # superuser URL: only to FIND the team; answers run as a member
    await pool.open()
    gateway = LLMGateway.from_settings(settings)
    try:
        if args.team_id:
            team_id, user_id = args.team_id, await member_of(pool, args.team_id)
        else:
            team_id, user_id = await find_team(pool)
        claims = {"sub": str(user_id), "role": "authenticated"}
        store = EvalStore()
        cache = SemanticCache(PgCacheBackend(pool), threshold=settings.semantic_cache_threshold,
                              ttl=timedelta(days=settings.semantic_cache_ttl_days))
        searcher = HybridSearcher(pool, gateway, SearchConfig.from_settings(settings), SearchState())
        service = AnswerService(gateway, searcher, store, cache, AnswerConfig.from_settings(settings))
        questions = load_questions()
        print(f"team {team_id} · {len(questions)} questions\n")

        rows = []
        for q in questions:
            conversation_id = uuid4()
            store.history[conversation_id] = q.history
            content, citations, done, error = "", [], {}, None
            async for event in service.answer(q.question, claims, [team_id], conversation_id=conversation_id):
                if event.event == "citations":
                    content, citations = event.data["content"], event.data["citations"]
                elif event.event == "done":
                    done = event.data
                elif event.event == "error":
                    error = event.data["message"]
            answerable = bool(q.expected)
            cited = any(is_hit(c["heading_path"], q.expected) for c in citations) if answerable else None
            fact = compact(q.fact) in compact(content) if answerable else None
            refused = None if answerable else done.get("status") == "not_found" or "찾을 수 없습니다" in content
            rows.append((q, cited, fact, refused, done, error, content))

        def mark(value: bool | None) -> str:
            return "-" if value is None else ("✓" if value else "✗")

        print(f"{'id':<4} {'type':<10} {'question':<30} {'cited':>5} {'fact':>5} {'refuse':>6}  "
              f"{'status':<10} {'model':<22} {'latency':>8} {'cache':>5}")
        for q, cited, fact, refused, done, error, _ in rows:
            print(f"{q.id:<4} {q.type:<10} {q.question[:28]:<30} {mark(cited):>5} {mark(fact):>5} {mark(refused):>6}  "
                  f"{(done.get('status') or 'error'):<10} {(done.get('model') or '-')[:22]:<22} "
                  f"{done.get('latency_ms', 0):>6}ms {('yes' if done.get('cache_hit') else 'no'):>5}"
                  + (f"  ERROR: {error}" if error else ""))

        answerable = [r for r in rows if r[0].expected]
        no_answer = [r for r in rows if not r[0].expected]
        latencies = sorted(r[4].get("latency_ms", 0) for r in rows)
        print(f"\nTotals: cited expected article {sum(bool(r[1]) for r in answerable)}/{len(answerable)} · "
              f"key fact {sum(bool(r[2]) for r in answerable)}/{len(answerable)} · "
              f"correct refusals {sum(bool(r[3]) for r in no_answer)}/{len(no_answer)} · "
              f"cache hits {sum(bool(r[4].get('cache_hit')) for r in rows)}/{len(rows)} · "
              f"errors {sum(r[5] is not None for r in rows)} · median latency {latencies[len(latencies) // 2]} ms")

        print("\nAnswers:")
        for q, *_, content in rows:
            print(f"  {q.id} {content[:160].replace(chr(10), ' ')}")
    finally:
        await gateway.aclose()
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
