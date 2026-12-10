"""Quick answer evaluation (an early preview of Step 12).

Runs the 12 questions in evals/answer_quick.jsonl ONCE through the real answer service
(search + answer model + semantic cache) against the 취업규칙 document in the local database,
and prints per question:
    cited the expected article?  contains the key fact?  correct refusal (no-answer questions)?
    model, latency, cache hit
plus totals. Conversations are NOT saved (an in-memory store); the semantic cache IS real,
so running the script twice shows cache hits the second time.

Usage (from api/, with `supabase start` and the 취업규칙 fixture uploaded and embedded):
    uv run python -m evals.run_answer_quick [--team-id UUID] [--answer-language auto|ko|en]

--fresh: no upload needed. A throw-away eval organization gets the 취업규칙 fixture (parsed,
chunked and embedded with the configured embedding model), and is deleted afterwards.
--answer-language en (Feature 2): every answer must be English; the key fact is checked by its
number ("15일" -> "15") and a refusal must be the English "not found" text.
"""

import argparse
import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from app.config import get_settings
from core.db import create_pool
from core.llm.gateway import LLMGateway
from core.ingestion.chunking import chunk_document
from core.ingestion.registry import parse_document
from core.rag.cache import PgCacheBackend, SemanticCache
from core.rag.prompt import NOT_FOUND_EN, resolve_language
from core.rag.service import AnswerConfig, AnswerService
from core.rag.store import AssistantRecord
from core.retrieval.query import HistoryMessage
from core.retrieval.search import HybridSearcher, SearchConfig, SearchState
from evals.config import IngestionConfig
from evals.eval_org import EvalOrg, create_eval_org, delete_eval_org
from evals.ingest import ChunkedDocument, CorpusDocument, chunk_settings, ingest
from evals.run_search_quick import find_team, is_hit, member_of

QUESTIONS = Path(__file__).with_name("answer_quick.jsonl")
FIXTURE = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "취업규칙-generated.docx"
_HANGUL = re.compile(r"[가-힣]")


def is_english(text: str) -> bool:
    """English answer: Korean only inside parentheses (e.g. "Article 10 (제10조)") or quotes."""
    outside = re.sub(r"\([^)]*\)|“[^”]*”|\"[^\"]*\"", "", text)
    letters = re.findall(r"[A-Za-z가-힣]", outside)
    return bool(letters) and sum(bool(_HANGUL.match(c)) for c in letters) / len(letters) < 0.1


async def fresh_team(pool: Any, gateway: LLMGateway) -> tuple[EvalOrg, UUID, UUID]:
    """A throw-away eval org whose General team holds the 취업규칙 fixture."""
    org = await create_eval_org(pool, get_settings(), "answer-quick")
    ing = IngestionConfig()
    parsed = parse_document(FIXTURE.read_bytes(), "docx", "취업규칙")
    doc = ChunkedDocument(CorpusDocument("취업규칙", FIXTURE.name, "docx"), parsed,
                          chunk_document(parsed, chunk_settings(ing)))
    await ingest(pool, gateway, org.org_id, org.default_team_id, org.user_id, ing, docs=[doc])
    return org, org.default_team_id, org.user_id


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
    parser.add_argument("--answer-language", choices=["auto", "ko", "en"], default="auto",
                        help="profiles.answer_language to simulate (Feature 2)")
    parser.add_argument("--fresh", action="store_true", help="use a throw-away eval org with the fixture")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)

    settings = get_settings()
    pool = create_pool(settings.database_url)  # superuser URL: only to FIND the team; answers run as a member
    await pool.open()
    gateway = LLMGateway.from_settings(settings)
    org: EvalOrg | None = None
    try:
        if args.fresh:
            org, team_id, user_id = await fresh_team(pool, gateway)
        elif args.team_id:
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
        english = args.answer_language == "en"
        print(f"team {team_id} · {len(questions)} questions · answer language {args.answer_language}\n")

        rows = []
        for q in questions:
            conversation_id = uuid4()
            store.history[conversation_id] = q.history
            content, citations, done, error = "", [], {}, None
            language = resolve_language(args.answer_language, q.question)
            async for event in service.answer(q.question, claims, [team_id], conversation_id=conversation_id,
                                              language=language):
                if event.event == "citations":
                    content, citations = event.data["content"], event.data["citations"]
                elif event.event == "done":
                    done = event.data
                elif event.event == "error":
                    error = event.data["message"]
            answerable = bool(q.expected)
            cited = any(is_hit(c["heading_path"], q.expected) for c in citations) if answerable else None
            if english:  # the number of the fact ("15일" -> "15") must be in the English answer
                digits = re.sub(r"\D", "", q.fact)
                fact = (digits in re.sub(r"[,\s]", "", content) if digits else compact(q.fact) in compact(content)) \
                    if answerable else None
                refused = None if answerable else done.get("status") == "not_found" and NOT_FOUND_EN in content
            else:
                fact = compact(q.fact) in compact(content) if answerable else None
                refused = None if answerable else done.get("status") == "not_found" or "찾을 수 없습니다" in content
            rows.append((q, cited, fact, refused, done, error, content, is_english(content) if english else None))

        def mark(value: bool | None) -> str:
            return "-" if value is None else ("✓" if value else "✗")

        print(f"{'id':<4} {'type':<10} {'question':<30} {'cited':>5} {'fact':>5} {'refuse':>6} {'en':>3}  "
              f"{'status':<10} {'model':<22} {'latency':>8} {'cache':>5}")
        for q, cited, fact, refused, done, error, _, en in rows:
            print(f"{q.id:<4} {q.type:<10} {q.question[:28]:<30} {mark(cited):>5} {mark(fact):>5} {mark(refused):>6} "
                  f"{mark(en):>3}  "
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
              f"errors {sum(r[5] is not None for r in rows)} · median latency {latencies[len(latencies) // 2]} ms"
              + (f" · English answers {sum(bool(r[7]) for r in rows)}/{len(rows)}" if english else ""))

        print("\nAnswers:")
        for q, *_, content, _en in rows:
            print(f"  {q.id} {content[:160].replace(chr(10), ' ')}")
    finally:
        if org is not None:
            await delete_eval_org(pool, org)
        await gateway.aclose()
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
