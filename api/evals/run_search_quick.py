"""Quick search evaluation (an early preview of Step 12).

Runs the 12 questions in evals/search_quick.jsonl against the 취업규칙 document in the local
database, in 4 configurations, and prints hit@1, hit@5 and MRR for each:

    keyword          keyword search only (no reranking)
    vector           vector search only (no reranking)
    hybrid           keyword + vector, fused with RRF (no reranking)
    hybrid+rerank    the full pipeline

Query rewriting is automatic in every configuration. One searcher (and so one cache) is
shared, so each question is rewritten and embedded ONCE, not 4 times.

Usage (from api/, with `supabase start` and the 취업규칙 fixture uploaded and embedded):
    uv run python -m evals.run_search_quick [--team-id UUID]

The search runs AS a member of that team (RLS applies), like a real request.
"""

import argparse
import asyncio
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from app.config import get_settings
from core.db import create_pool
from core.llm.gateway import LLMGateway
from core.retrieval.fusion import matches_ref
from core.retrieval.query import HistoryMessage, find_refs
from core.retrieval.search import HybridSearcher, SearchConfig, SearchMode, SearchOptions, SearchResponse, SearchState

QUESTIONS = Path(__file__).with_name("search_quick.jsonl")
TOP_K = 5
CONFIGS: list[tuple[str, SearchMode, bool]] = [
    ("keyword", "keyword", False),
    ("vector", "vector", False),
    ("hybrid", "hybrid", False),
    ("hybrid+rerank", "hybrid", True),
]


@dataclass
class Question:
    id: str
    type: str
    question: str
    expected: list[str]  # "제12조", "부칙 제1조"; empty = the document has no answer
    history: list[HistoryMessage]


def load_questions() -> list[Question]:
    rows = [json.loads(line) for line in QUESTIONS.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [
        Question(r["id"], r["type"], r["question"], r["expected"], [HistoryMessage(**m) for m in r.get("history", [])])
        for r in rows
    ]


def is_hit(heading_path: list[str], expected: list[str]) -> bool:
    """Same exact-article rule as the article boost (제1조 != 제12조, 부칙 제1조 != 제1조)."""
    for label in expected:
        refs = find_refs(label)
        if any(matches_ref(heading_path, ref, refs.addenda) for ref in refs.articles):
            return True
    return False


def first_hit_rank(response: SearchResponse, expected: list[str]) -> int | None:
    for rank, result in enumerate(response.results[:TOP_K], start=1):
        if is_hit(result.heading_path, expected):
            return rank
    return None


async def find_team(pool: Any) -> tuple[UUID, UUID]:
    """The newest team with a fully embedded '취업규칙' document, and one of its members."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            select d.team_id, tm.user_id from public.documents d
            join public.team_members tm on tm.team_id = d.team_id
            where d.title = '취업규칙' and d.status = 'ready' and d.embedding_status = 'done'
            order by d.created_at desc limit 1
            """
        )
        row = await cur.fetchone()
    if row is None:
        raise SystemExit("No embedded '취업규칙' document found. Upload tests/fixtures/취업규칙-generated.docx first.")
    return row["team_id"], row["user_id"]


async def member_of(pool: Any, team_id: UUID) -> UUID:
    async with pool.connection() as conn:
        cur = await conn.execute("select user_id from public.team_members where team_id = %s limit 1", (team_id,))
        row = await cur.fetchone()
    if row is None:
        raise SystemExit(f"Team {team_id} has no members.")
    user_id: UUID = row["user_id"]
    return user_id


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--team-id", type=UUID, help="team to search (default: newest team with 취업규칙)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)

    settings = get_settings()
    pool = create_pool(settings.database_url)  # superuser URL: only to FIND the team and a member
    await pool.open()
    gateway = LLMGateway.from_settings(settings)
    try:
        if args.team_id:
            team_id, user_id = args.team_id, await member_of(pool, args.team_id)
        else:
            team_id, user_id = await find_team(pool)
        claims = {"sub": str(user_id), "role": "authenticated"}  # searches run as this member (RLS)
        searcher = HybridSearcher(pool, gateway, SearchConfig.from_settings(settings), SearchState())
        questions = load_questions()
        print(f"team {team_id} · {len(questions)} questions · top_k={TOP_K}\n")

        ranks: dict[str, dict[str, int | None]] = {name: {} for name, _, _ in CONFIGS}
        no_answer_ok: dict[str, dict[str, bool]] = {name: {} for name, _, _ in CONFIGS}
        rerank_failures: list[str] = []
        for name, mode, use_rerank in CONFIGS:
            for q in questions:
                response = await searcher.search(
                    q.question, claims, [team_id], history=q.history, top_k=TOP_K,
                    options=SearchOptions(mode=mode, rerank=use_rerank),
                )
                if use_rerank and not response.reranked:
                    rerank_failures.append(q.id)
                if q.expected:
                    ranks[name][q.id] = first_hit_rank(response, q.expected)
                else:
                    no_answer_ok[name][q.id] = not response.has_relevant_results
                if name == "hybrid+rerank":
                    top = response.results[0] if response.results else None
                    top_label = f"{top.heading_path[-1]} ({top.scores.rerank})" if top else "-"
                    print(f"  {q.id} {q.type:<10} {q.question[:24]:<26} → {response.standalone_query[:30]:<32} "
                          f"top: {top_label}  relevant={response.has_relevant_results}")

        print("\nPer question: rank of the first correct article in the top 5 (- = not found)")
        answerable = [q for q in questions if q.expected]
        print(f"  {'id':<4} {'type':<10} " + " ".join(f"{n:>14}" for n, _, _ in CONFIGS))
        for q in answerable:
            cells = [ranks[n][q.id] for n, _, _ in CONFIGS]
            print(f"  {q.id:<4} {q.type:<10} " + " ".join(f"{(str(c) if c else '-'):>14}" for c in cells))

        print(f"\nResults ({len(answerable)} answerable questions, {len(questions) - len(answerable)} without an answer)")
        header = f"| {'configuration':<14} | hit@1 | hit@5 |  MRR  | no-answer detected |"
        print(header)
        print("|" + "|".join("-" * (len(part)) for part in header.split("|")[1:-1]) + "|")
        for name, _, use_rerank in CONFIGS:
            found = list(ranks[name].values())
            hit1 = sum(1 for r in found if r == 1) / len(found)
            hit5 = sum(1 for r in found if r is not None) / len(found)
            mrr = sum(1 / r for r in found if r) / len(found)
            detected = no_answer_ok[name]
            na = f"{sum(detected.values())}/{len(detected)}" if use_rerank else "n/a (no reranker)"
            print(f"| {name:<14} | {hit1:5.2f} | {hit5:5.2f} | {mrr:5.3f} | {na:<18} |")

        print(f"\nLLM calls saved by the caches: rewrites {searcher.state.rewrites.hits}, "
              f"embeddings {searcher.state.embeddings.hits}")
        if rerank_failures:
            print(f"WARNING: reranking failed for {rerank_failures} (fused order was used)")
    finally:
        await gateway.aclose()
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
