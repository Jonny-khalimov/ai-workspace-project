"""Draft the test set with an LLM, validate it automatically, then STOP for human review.

    uv run python -m evals.generate_dataset --dry-run      # calls + tokens, no API use
    uv run python -m evals.generate_dataset                # writes datasets/main.jsonl (reviewed: false)
    uv run python -m evals.generate_dataset --review       # print 20 random items again

1. The whole corpus (as sections: document + article/heading + text) goes into one prompt per
   batch, with instructions for ONE category ("simple", "paraphrase", ...). The model returns
   JSON items: question, history, language, gold sources, key facts, notes.
2. Every item is validated WITHOUT an LLM: the gold document and article exist, every key fact is
   written in the gold text (numbers compared by value), category rules hold (제N조 in article
   questions, English in English questions, history in follow-ups, no gold in no-answer items).
   Invalid items are dropped and listed in datasets/generation_report.json with the reason.
3. Items are written with "reviewed": false. A human reviews them (fix or delete, set
   "reviewed": true); runs use only reviewed items unless --include-unreviewed.
Calls go through the eval disk cache, so re-running with the same settings costs nothing.
"""

import argparse
import asyncio
import json
import logging
from collections import defaultdict
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from app.config import get_settings
from core.llm.types import ChatMessage
from core.rag.prompt import detect_language
from core.retrieval.query import HistoryMessage, find_refs
from core.tokens import estimate_tokens
from evals.cache import CACHE_DIR, DiskCache, UsageLedger, make_gateway
from evals.gold import compact, fact_in_text
from evals.schema import DATASETS, TARGET_COUNTS, EvalItem, GoldSource, load_items, sample, save_items
from evals.sections import corpus_sections, document_titles, gold_text, sections_for

GENERATOR_MODELS = ["gemini-3.8-flash", "gemini-3.5-flash-lite"]  # strongest first; 11 calls of 3.8-flash's 20/day
PREFIX = {"simple": "s", "paraphrase": "p", "article_ref": "a", "table": "t", "multi_doc": "m", "version": "v",
          "follow_up": "f", "english": "e", "no_answer": "n"}

V1, V2 = "취업규칙", "취업규칙 (2026년 개정)"

SYSTEM = """You write evaluation questions for a Korean company-document assistant (RAG).
The company (주)한빛테크 is fictional. You get the full corpus as sections:
"### <document title> | <section>" followed by the text. Write realistic questions an employee
would type into the assistant.

Return ONLY JSON: {"items": [{"question", "history", "language", "gold_sources", "key_facts", "notes"}]}
- gold_sources: [{"document": <exact document title>, "section": <article like "제10조" or "부칙 제1조",
  or the exact heading after "|" for documents without articles, e.g. "경조금", "3. 첫 주에 할 일";
  "" only for a document without headings>}]. List EVERY section needed to answer, nothing else.
- key_facts: 1-3 short strings COPIED EXACTLY from the gold text that a correct answer must contain
  (numbers with their unit as written: "15일", "100,000원", "90일"). You may add a common alternative
  form after "|", e.g. "1,000,000원|100만 원". Never write facts that are not literally in the text.
- history: [] unless asked for follow-ups: [{"role": "user", ...}, {"role": "assistant", ...}].
- language: "ko" or "en" (the language of the question).
- notes: one short English sentence on what the item tests.
Vary wording and topics; do not repeat a question. Do not mention section numbers unless asked."""

CATEGORY_RULES: dict[str, str] = {
    "simple": "Category SIMPLE: plain Korean questions answerable from ONE section, using mostly the document's "
              "own words. Only use these documents: {docs}.",
    "paraphrase": "Category PARAPHRASE: Korean questions answerable from ONE section, but phrased with synonyms, "
                  "colloquial words or a situation instead of the document's terms (e.g. '가족이 돌아가시면 며칠 쉬어요?' "
                  "for 경조사휴가, '비번 얼마나 자주 바꿔야 돼요?' for 비밀번호 변경). Avoid the section's key nouns.",
    "article_ref": "Category ARTICLE_REF: Korean questions that name the article explicitly, e.g. '취업규칙 제6조에서 "
                   "정한 연장근무 한도는?', '정보보안 정책 제9조 내용 알려줘'. Name the document too. gold = that article.",
    "table": "Category TABLE: Korean questions whose answer is ONE cell of a table (경비 처리 규정 제4조 table, "
             "the 연차 table in 취업규칙 제10조, and the sheets of 복리후생 안내). Ask about a specific row and column, "
             "e.g. '과장 해외 숙박비 한도', '근속 7년이면 연차 며칠?'.",
    "multi_doc": "Category MULTI_DOC: Korean questions that need TWO documents, with both in gold_sources and a key "
                 "fact from each. Good pairs: 결혼 휴가 (취업규칙 제12조) + 경조금 (복리후생 안내 '경조금'); 숙박비 "
                 "(취업규칙 제13조 + 경비 처리 규정 제4조); 재택근무 (취업규칙 (2026년 개정) 제16조 + 재택근무 운영 지침); "
                 "보안교육 (정보보안 정책 제15조 + 신입사원 온보딩 가이드 '3. 첫 주에 할 일'); VPN (정보보안 정책 제8조 + "
                 "재택근무 운영 지침 제5조); 경비 지급일 (취업규칙 제15조 + 경비 처리 규정 제10조).",
    "version": f"Category VERSION: '{V1}' (in force from 2025) and '{V2}' (from 2026-03-01) conflict: 연차 15일 vs 16일 "
               "(제10조), 배우자 출산휴가 10일 vs 20일 (제12조), 시행일 (부칙 제1조), 제14조(법인카드) exists only in "
               "the 2025 version, 제16조(재택근무) only in the 2026 version. Write Korean questions that say WHICH "
               "version they mean ('개정된 취업규칙 기준', '개정 전 규정에서는', '2026년 개정으로 뭐가 바뀌었어?'); "
               "gold = the version(s) needed (both for 'what changed'). notes must say which version is right.",
    "follow_up": "Category FOLLOW_UP: a 2-message history (a Korean user question + the assistant's correct, short "
                 "answer from the documents) and then an elliptical Korean follow-up that only makes sense with the "
                 "history, e.g. history about 국내 숙박비 -> '그럼 부장은요?', about 연차 -> '3년 넘게 일하면요?'. "
                 "gold and key_facts are for the FOLLOW-UP question.",
    "english": "Category ENGLISH: questions written in ENGLISH about the Korean documents (an English-speaking "
               "employee), answerable from one section. language = \"en\". key_facts are the Korean strings or numbers "
               "from the text (e.g. \"90일|90 days\").",
    "no_answer": "Category NO_ANSWER: plausible Korean questions an employee might ask that the corpus does NOT "
                 "answer at all, not even partly (e.g. 연봉 인상률, 퇴직금 계산, 사내 식당 메뉴, 출산 '경조금' for "
                 "grandchildren, 해외 지사 위치). Stay near the corpus topics so search finds similar-looking text. "
                 "gold_sources = [] and key_facts = []. notes: why the corpus does not answer it.",
}


@dataclass(frozen=True)
class Batch:
    category: str
    count: int
    docs: tuple[str, ...] = ()


BATCHES = [
    Batch("simple", 12, (V1, "경비 처리 규정")),
    Batch("simple", 12, ("정보보안 정책", "재택근무 운영 지침")),
    Batch("simple", 12, ("신입사원 온보딩 가이드", "복리후생 안내", "보도자료 (한국형발사체 명칭)")),
    Batch("paraphrase", 18),
    Batch("article_ref", 10),
    Batch("table", 13),
    Batch("multi_doc", 11),
    Batch("version", 8),
    Batch("follow_up", 11),
    Batch("english", 8),
    Batch("no_answer", 13),
]


class DraftItem(BaseModel):
    question: str = Field(max_length=400)
    history: list[HistoryMessage] = Field(default_factory=list)
    language: Literal["ko", "en"] = "ko"
    gold_sources: list[GoldSource] = Field(default_factory=list)
    key_facts: list[str] = Field(default_factory=list)
    notes: str = ""


class Drafts(BaseModel):
    items: list[DraftItem]


def corpus_prompt() -> str:
    parts = []
    for s in corpus_sections():
        parts.append(f"### {s.document} | {s.label or '(no heading)'}\n{s.text}")
    return "\n\n".join(parts)


def batch_messages(batch: Batch) -> list[ChatMessage]:
    rule = CATEGORY_RULES[batch.category].format(docs=", ".join(batch.docs) or "any")
    user = f"CORPUS:\n\n{corpus_prompt()}\n\nTASK: {rule}\nWrite exactly {batch.count} items."
    return [ChatMessage(role="system", content=SYSTEM), ChatMessage(role="user", content=user)]


def validate_draft(category: str, d: DraftItem, check_facts: bool = True) -> str | None:
    """Why this drafted item is invalid, or None if it passes every automatic check."""
    q = d.question.strip()
    if not 4 <= len(q) <= 300:
        return "question too short or too long"
    titles = {compact(t): t for t in document_titles()}
    if category == "no_answer":
        if d.gold_sources or d.key_facts:
            return "no_answer item has gold sources or key facts"
        return None
    if not d.gold_sources:
        return "no gold source"
    for g in d.gold_sources:
        unknown = [doc for doc in g.documents if compact(doc) not in titles]
        if unknown or not g.documents:
            return f"unknown document '{g.document}'"
        g.document = "|".join(titles[compact(doc)] for doc in g.documents)
        if any(not sections_for(GoldSource(document=doc, section=g.section)) for doc in g.documents):
            return f"section '{g.section}' not found in '{g.document}'"
    if not d.key_facts:
        return "no key facts"
    if not check_facts:
        d = d.model_copy(update={"key_facts": []})
    text = gold_text(d.gold_sources)
    for fact in d.key_facts:
        if not fact_in_text(fact, text):
            return f"key fact '{fact}' is not in the gold text"
    for g in d.gold_sources:  # "A|B": the answer must be in EVERY alternative, or "either" is wrong
        for doc in g.documents[1:]:
            alt = gold_text([GoldSource(document=doc, section=g.section)])
            if any(not fact_in_text(f, alt) for f in d.key_facts if fact_in_text(f, gold_text([g]))):
                return f"'{doc}' {g.section} does not contain the same facts (versions differ)"
    if category == "multi_doc" and len({g.document for g in d.gold_sources}) < 2:
        return "multi_doc item needs two documents"
    if category == "article_ref" and not find_refs(q).articles:
        return "article_ref question does not name 제N조"
    if category == "english" and (d.language != "en" or detect_language(q) != "en"):
        return "english item is not in English"
    if category != "english" and detect_language(q) != "ko":
        return "question is not in Korean"
    if category == "follow_up" and (len(d.history) < 2 or d.history[-1].role != "assistant"):
        return "follow_up needs a user + assistant history"
    if category == "version" and not any(doc in (V1, V2) for g in d.gold_sources for doc in g.documents):
        return "version item must point at a 취업규칙 version"
    return None


def to_items(drafts: dict[str, list[DraftItem]]) -> tuple[list[EvalItem], list[dict[str, str]]]:
    items: list[EvalItem] = []
    dropped: list[dict[str, str]] = []
    seen: set[str] = set()
    for category, rows in drafts.items():
        kept = 0
        for d in rows:
            reason = validate_draft(category, d)
            key = compact(d.question)
            if reason is None and key in seen:
                reason = "duplicate question"
            if reason is None and kept >= TARGET_COUNTS[category]:
                reason = "over the target count"
            if reason:
                dropped.append({"category": category, "question": d.question, "reason": reason})
                continue
            seen.add(key)
            kept += 1
            items.append(EvalItem(
                id=f"{PREFIX[category]}{kept:03d}", category=category, question=d.question.strip(),  # type: ignore[arg-type]
                history=d.history, language="en" if category == "english" else "ko",
                gold_sources=d.gold_sources, key_facts=d.key_facts,
                expected_behavior="refuse" if category == "no_answer" else "answer",
                notes=d.notes, reviewed=False,
            ))
    return items, dropped


def review_table(items: list[EvalItem], n: int = 20) -> str:
    lines = ["| id | category | question | gold | key facts |", "|---|---|---|---|---|"]
    for i in sorted(sample(items, n), key=lambda i: i.id):
        history = f" (after: {i.history[0].content[:30]}…)" if i.history else ""
        gold = "; ".join(f"{g.document} {g.section}".strip() for g in i.gold_sources) or "— (refuse)"
        facts = ", ".join(i.key_facts) or "—"
        lines.append(f"| {i.id} | {i.category} | {i.question}{history} | {gold} | {facts} |".replace("\n", " "))
    return "\n".join(lines)


async def generate(models: list[str]) -> dict[str, list[DraftItem]]:
    settings = get_settings()
    cache = DiskCache(CACHE_DIR)
    gateway = make_gateway(settings, cache, UsageLedger(CACHE_DIR), chains={"json": models})
    drafts: dict[str, list[DraftItem]] = defaultdict(list)
    try:
        for batch in BATCHES:
            result = await gateway.generate_json(batch_messages(batch), Drafts, task="json", temperature=0.7,
                                                 max_tokens=8000)
            drafts[batch.category].extend(result.data.items)
            print(f"  {batch.category:<12} {len(result.data.items):>3} drafted by {result.response.model}"
                  f" ({result.response.tokens_in:,} tokens in)")
    finally:
        await gateway.aclose()
    print(f"cache: {cache.hits} hits, {cache.misses} misses")
    return drafts


def check_items(items: list[EvalItem]) -> list[str]:
    """Re-run every automatic check on the (hand-edited) file: problems as 'id: reason'."""
    problems = []
    for item in items:
        draft = DraftItem(question=item.question, history=item.history, language=item.language,
                          gold_sources=[g.model_copy() for g in item.gold_sources], key_facts=item.key_facts)
        reason = validate_draft(item.category, draft, check_facts=item.facts_in_gold)
        if reason:
            problems.append(f"{item.id}: {reason}")
    return problems


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--review", action="store_true", help="check the edited file against the corpus and print 20 random items")
    parser.add_argument("--force", action="store_true", help="overwrite main.jsonl even if items were reviewed")
    parser.add_argument("--model", action="append", help="generator model(s), in order (default: 3.8-flash, 3.5-flash-lite)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    path = DATASETS / "main.jsonl"

    if args.review:
        items = load_items(path)  # fails on a format error (bad JSON, unknown field, duplicate id)
        print(review_table(items))
        counts = {c: sum(i.category == c for i in items) for c in TARGET_COUNTS}
        print(f"\n{len(items)} items, {sum(i.reviewed for i in items)} reviewed; {counts}")
        problems = check_items(items)
        for problem in problems:
            print("PROBLEM", problem)
        if problems:
            raise SystemExit(1)
        print("all items pass the corpus checks")
        return
    models = args.model or GENERATOR_MODELS
    if args.dry_run:
        prompt_tokens = sum(estimate_tokens(m.content) for m in batch_messages(BATCHES[0]))
        print(f"{len(BATCHES)} calls to {models[0]} (fallback: {', '.join(models[1:]) or 'none'}), "
              f"~{prompt_tokens:,} prompt tokens each, ~{len(BATCHES) * prompt_tokens:,} in total "
              f"(+ about 3,000 output tokens per call).")
        return
    if path.exists() and any(i.reviewed for i in load_items(path)) and not args.force:
        raise SystemExit(f"{path} has reviewed items; use --force to overwrite them.")
    drafts = asyncio.run(generate(models))
    items, dropped = to_items(drafts)
    DATASETS.mkdir(exist_ok=True)
    save_items(path, items)
    counts = {c: sum(i.category == c for i in items) for c in TARGET_COUNTS}
    (DATASETS / "generation_report.json").write_text(
        json.dumps({"models": models, "kept": counts, "dropped": dropped}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"\nwrote {path.name}: {len(items)} items {counts}; dropped {len(dropped)} (see generation_report.json)\n")
    print(review_table(items))


if __name__ == "__main__":
    main()
