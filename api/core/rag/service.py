"""Answer service (shared core): question -> grounded, cited, streamed answer.

    1. load history (RLS)           2. understand the query (rewrite + embed, cached)
    3. semantic cache lookup        4. hybrid search (rewrite + rerank)
    5. not relevant? -> "not found" WITHOUT an answer-LLM call, closest passages as "related"
    6. build the prompt (token budget) and stream the answer through the gateway
    7. citation post-processing     8. save everything (+ cache good answers)

`stream()` yields ChatEvents in this order:
    meta -> status(searching) -> status(generating) -> sources -> token* -> citations -> done
         [-> title]   (new conversation + CHAT_AUTO_TITLE: a short LLM-made title)
or an `error` event instead of the rest. If the consumer goes away (the user pressed Stop),
the partial answer is saved with status "stopped".

Step 13: the whole turn runs in a `usage_scope`, so every LLM call it makes (rewrite, embed,
rerank, answer) lands in that scope's `calls`. The saved message and the `done` event carry the
TOTAL tokens/cost of the request plus a per-task breakdown (the same numbers as summing the
llm_calls rows with this request_id).
"""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

import anyio

from app.config import Settings
from core.llm.errors import AllProvidersBusyError, LLMError
from core.llm.gateway import LLMGateway
from core.rag.cache import CacheHit, LookupReport, SemanticCache, should_cache
from core.rag.citations import CitationResult, citation_for, process_citations
from core.llm.types import ChatMessage
from core.observability.prometheus import observe_cache_lookup
from core.observability.request_context import get_request_id
from core.observability.usage import UsageContext, summarize_usage, usage_scope
from core.rag.prompt import (
    Language,
    PromptSource,
    answer_token_budget,
    build_prompt,
    detect_language,
    not_found_message,
    strip_citations,
    trim_history,
)
from core.security.canary import CanaryGuard, new_canary, safe_message
from core.rag.store import AssistantRecord, ChatStore, MessageStatus, history_limit, make_title
from core.retrieval.query import HistoryMessage
from core.retrieval.search import QueryUnderstanding, SearchOptions, SearchResponse, SearchResult

logger = logging.getLogger(__name__)

type Claims = dict[str, Any]
type EventName = Literal[
    "meta", "status", "sources", "token", "citations", "done", "error", "title",
    "agent_step", "tool_result", "approval_required",  # Step 10: agent runs
]

CACHED_PIECE_CHARS = 24  # a cached answer is streamed in pieces of this size
AUTO_TITLE_CHARS = 20
AUTO_TITLE_TIMEOUT_S = 8.0
AUTO_TITLE_PROMPT = (
    "다음 질문과 답변을 보고 대화 제목을 한국어로 짧게 지으세요. 20자 이내, 따옴표와 마침표 없이 "
    "제목만 쓰세요. 영어 질문이면 영어로 짓되 20자 이내로 쓰세요."
)


class SecurityEvents(Protocol):
    """Where security events go (the Postgres security_events table in the API)."""

    async def record(self, type_: str, claims: Claims, details: dict[str, Any]) -> None: ...


class Searcher(Protocol):
    async def understand(self, query: str, history: Sequence[HistoryMessage] | None = None) -> QueryUnderstanding: ...

    async def search(
        self,
        query: str,
        claims: Claims,
        team_ids: Sequence[UUID],
        document_ids: Sequence[UUID] | None = None,
        history: Sequence[HistoryMessage] | None = None,
        top_k: int = 5,
        options: SearchOptions | None = None,
    ) -> SearchResponse: ...


@dataclass(frozen=True)
class AnswerConfig:
    top_k: int = 5
    max_tokens: int = 1024
    temperature: float = 0.2
    budget_ratio: float = 0.8
    min_source_chars: int = 300
    history_turns: int = 4
    history_chars: int = 600
    related_count: int = 3
    auto_title: bool = False

    @classmethod
    def from_settings(cls, s: Settings) -> "AnswerConfig":
        return cls(
            top_k=s.answer_top_k,
            max_tokens=s.answer_max_tokens,
            temperature=s.answer_temperature,
            budget_ratio=s.answer_budget_ratio,
            min_source_chars=s.answer_min_source_chars,
            history_turns=s.chat_history_turns,
            history_chars=s.chat_history_message_chars,
            related_count=s.related_sources_count,
            auto_title=s.chat_auto_title,
        )


@dataclass(frozen=True)
class ChatEvent:
    event: EventName
    data: dict[str, Any]


@dataclass(frozen=True)
class Turn:
    """One question in one conversation, after the conversation and user message exist."""

    question: str
    claims: Claims
    team_ids: list[UUID]
    conversation_id: UUID
    conversation_title: str
    new_conversation: bool
    user_message_id: UUID
    assistant_message_id: UUID
    history: list[HistoryMessage]
    document_ids: list[UUID] = field(default_factory=list)  # empty = all documents of the teams
    bypass_cache: bool = False  # "regenerate": don't serve a cached answer, replace it instead
    # Feature 2: the answer language of this turn (None = the language of the question) and
    # whether the user's private documents are searched too (then the shared cache is skipped:
    # an answer built from private documents must never be stored where teammates can hit it).
    language: Language | None = None
    include_private: bool = False

    @property
    def answer_language(self) -> Language:
        return self.language or detect_language(self.question)


@dataclass
class _Progress:
    """What we know so far; used to save a partial answer at any moment."""

    started: float = field(default_factory=time.perf_counter)
    parts: list[str] = field(default_factory=list)
    sources: list[PromptSource] = field(default_factory=list)
    model: str | None = None
    provider: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    cost_usd: float | None = None
    timings: dict[str, int] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    saved: bool = False
    usage: UsageContext | None = None  # this turn's LLM calls (for the request's total cost)

    def track(self, name: str, since: float) -> None:
        self.timings[name] = int((time.perf_counter() - since) * 1000)

    @property
    def elapsed_ms(self) -> int:
        return int((time.perf_counter() - self.started) * 1000)


def source_from_result(n: int, r: SearchResult) -> PromptSource:
    return PromptSource(
        n=n,
        chunk_id=r.chunk_id,
        document_id=r.document_id,
        document_title=r.document_title,
        heading_path=r.heading_path,
        page_start=r.page_start,
        page_end=r.page_end,
        content=r.content,
        flagged=r.injection_flagged,
        unscanned=not r.injection_scanned,
        meeting=r.meeting,
    )


def _source_json(source: PromptSource) -> dict[str, Any]:
    return citation_for(source, source.n).model_dump(mode="json")


def clean_title(text: str, max_chars: int = AUTO_TITLE_CHARS) -> str:
    """First line of the model's output, without quotes, "제목:" or a final period."""
    line = next((ln.strip() for ln in text.strip().splitlines() if ln.strip()), "")
    for prefix in ("제목:", "제목 :", "Title:"):
        line = line.removeprefix(prefix).strip()
    for _ in range(2):  # '"제목".' -> '제목'
        line = line.strip("\"'“”‘’「」『』*# ").rstrip(".。").strip()
    return line if len(line) <= max_chars else line[: max_chars - 1].rstrip() + "…"


def friendly_error(err: BaseException) -> tuple[str, bool]:
    """(message for the user, retryable). Never shows internals."""
    if isinstance(err, AllProvidersBusyError):
        return "AI 모델이 지금 모두 바쁩니다. 잠시 후 다시 시도해 주세요.", True
    if isinstance(err, LLMError):
        return "답변을 만드는 중 AI 모델 오류가 발생했습니다. 다시 시도해 주세요.", True
    return "답변을 만드는 중 오류가 발생했습니다. 다시 시도해 주세요.", True


class AnswerService:
    def __init__(
        self,
        gateway: LLMGateway,
        searcher: Searcher,
        store: ChatStore,
        cache: SemanticCache | None,
        config: AnswerConfig | None = None,
        events: SecurityEvents | None = None,
    ) -> None:
        self.gateway = gateway
        self.searcher = searcher
        self.store = store
        self.cache = cache
        self.config = config or AnswerConfig()
        self.events = events

    # ---- public API ----------------------------------------------------------------------

    async def start_turn(
        self,
        question: str,
        claims: Claims,
        team_ids: Sequence[UUID],
        conversation_id: UUID | None = None,
        *,
        document_ids: Sequence[UUID] | None = None,
        regenerate: bool = False,
        language: Language | None = None,
        include_private: bool = False,
    ) -> Turn:
        """Create (or check) the conversation, load its history, save the user message.
        regenerate=True first removes the conversation's last question + answer (they are asked
        again) and skips the cache. Raises ConversationNotFoundError BEFORE streaming starts."""
        if not team_ids:
            raise ValueError("team_ids must not be empty")
        title = make_title(question)
        conv_id, created = await self.store.ensure_conversation(claims, conversation_id, title)
        if regenerate and not created:
            await self.store.delete_last_turn(claims, conv_id)
        history = [] if created else await self.store.load_history(
            claims, conv_id, history_limit(self.config.history_turns)
        )
        user_message_id = uuid4()
        await self.store.add_user_message(claims, conv_id, user_message_id, question)
        return Turn(
            question=question,
            claims=claims,
            team_ids=list(team_ids),
            conversation_id=conv_id,
            conversation_title=title,
            new_conversation=created,
            user_message_id=user_message_id,
            assistant_message_id=uuid4(),
            history=history,
            document_ids=sorted(set(document_ids or []), key=str),
            bypass_cache=regenerate,
            language=language,
            include_private=include_private,
        )

    async def answer(
        self,
        question: str,
        claims: Claims,
        team_ids: Sequence[UUID],
        conversation_id: UUID | None = None,
        *,
        document_ids: Sequence[UUID] | None = None,
        regenerate: bool = False,
        language: Language | None = None,
        include_private: bool = False,
    ) -> AsyncIterator[ChatEvent]:
        turn = await self.start_turn(
            question, claims, team_ids, conversation_id, document_ids=document_ids, regenerate=regenerate,
            language=language, include_private=include_private,
        )
        async for event in self.stream(turn):
            yield event

    async def stream(self, turn: Turn) -> AsyncIterator[ChatEvent]:
        p = _Progress()
        team_id = turn.team_ids[0] if len(turn.team_ids) == 1 else None  # one llm_calls team only if unambiguous
        with usage_scope(
            conversation_id=turn.conversation_id, message_id=turn.assistant_message_id, team_id=team_id
        ) as usage, self.gateway.tracer.stage("chat.answer") as root:
            p.usage = usage
            p.metadata["langfuse_trace_id"] = root.trace_id
            try:
                yield ChatEvent("meta", {
                    "conversation_id": str(turn.conversation_id),
                    "conversation_title": turn.conversation_title,
                    "new_conversation": turn.new_conversation,
                    "user_message_id": str(turn.user_message_id),
                    "assistant_message_id": str(turn.assistant_message_id),
                })
                yield ChatEvent("status", {"stage": "searching"})
                async for event in self._run(turn, p):
                    yield event
                root.update(status=p.metadata.get("status"), cache_hit=p.metadata.get("cache_hit", False),
                            sources=len(p.sources), timings_ms=p.timings)
                if turn.new_conversation and self.config.auto_title and p.metadata.get("status") in (
                    "complete", "not_found"
                ):
                    title = await self._auto_title(turn, "".join(p.parts))
                    if title:
                        yield ChatEvent("title", {"conversation_id": str(turn.conversation_id), "title": title})
            except Exception as err:  # noqa: BLE001  (any failure becomes a friendly error event)
                logger.exception("answer_failed conversation=%s", turn.conversation_id)
                p.metadata["error"] = f"{type(err).__name__}: {str(err)[:300]}"
                await self._save(turn, p, "error")
                message, retryable = friendly_error(err)
                yield ChatEvent("error", {"message": message, "retryable": retryable})
            finally:
                if not p.saved:
                    # The consumer went away mid-answer (Stop / closed tab): keep what we have.
                    # Shielded: the save must finish even though this task is being cancelled.
                    root.update(status="stopped", sources=len(p.sources), timings_ms=p.timings)
                    with anyio.CancelScope(shield=True):
                        await self._save(turn, p, "stopped")

    # ---- the pipeline ----------------------------------------------------------------------

    async def _run(self, turn: Turn, p: _Progress) -> AsyncIterator[ChatEvent]:
        cfg = self.config
        history = trim_history(turn.history, cfg.history_turns, cfg.history_chars)

        t = time.perf_counter()
        understanding = await self.searcher.understand(turn.question, history)
        p.track("understand", t)
        p.metadata.update(standalone_query=understanding.standalone_query, rewrite_status=understanding.rewrite_status,
                          answer_language=turn.answer_language, include_private=turn.include_private)
        use_cache = self.cache is not None and not turn.include_private

        # ---- semantic cache
        if (use_cache and understanding.vector is not None and understanding.embedding_model
                and not turn.bypass_cache):
            t = time.perf_counter()
            hit, report = await self._lookup(turn, understanding)
            p.track("cache_lookup", t)
            observe_cache_lookup(hit is not None)
            p.metadata["cache"] = {"similarity": report.similarity, "removed": report.removed}
            if hit is not None:
                async for event in self._serve_cached(turn, p, hit):
                    yield event
                return

        # ---- search (rewrite + embedding come from the searcher's caches now)
        options = SearchOptions(
            rewrite=False if understanding.rewrite_status == "failed" else None, include_private=turn.include_private
        )
        search = await self.searcher.search(
            turn.question, turn.claims, turn.team_ids, document_ids=turn.document_ids or None,
            history=history, top_k=cfg.top_k, options=options,
        )
        p.timings.update({f"search_{k}": v for k, v in search.timings_ms.items()})
        p.metadata.update(
            has_relevant_results=search.has_relevant_results,
            search_warnings=search.warnings,
            retrieved=[
                {"chunk_id": str(r.chunk_id), "document_id": str(r.document_id),
                 "rerank": r.scores.rerank, "rrf": r.scores.rrf}
                for r in search.results
            ],
            search_models=search.models.model_dump(),
        )

        if not search.has_relevant_results or not search.results:
            async for event in self._not_found(turn, p, search):
                yield event
            return

        # Document versions NOW (before generating), so a document reprocessed while we answer
        # makes the cache entry stale instead of hiding the change.
        versions = await self.cache.backend.document_versions(
            turn.claims, list({r.document_id for r in search.results})
        ) if self.cache is not None else {}

        # ---- prompt + token budget (+ a fresh random canary in the system prompt)
        sources = [source_from_result(i, r) for i, r in enumerate(search.results, start=1)]
        canary = new_canary()
        built = build_prompt(
            turn.question, sources, history,
            budget_tokens=answer_token_budget(self.gateway.chains["answer"], cfg.budget_ratio),
            max_answer_tokens=cfg.max_tokens,
            min_source_chars=cfg.min_source_chars,
            canary=canary,
            language=turn.answer_language,
        )
        p.sources = built.sources
        p.metadata.update(trimmed=built.report.as_dict(), sources=[str(s.chunk_id) for s in built.sources])
        flagged = [s.n for s in built.sources if s.flagged]
        if flagged:
            p.metadata["flagged_sources"] = flagged

        yield ChatEvent("status", {"stage": "generating"})
        yield ChatEvent("sources", {"kind": "sources", "sources": [_source_json(s) for s in built.sources]})

        # ---- stream the answer, through the canary filter
        t = time.perf_counter()
        guard = CanaryGuard(canary)
        finished = False
        try:
            async with aclosing(self.gateway.stream(
                built.messages, task="answer", temperature=cfg.temperature, max_tokens=cfg.max_tokens
            )) as stream:
                async for chunk in stream:
                    p.model, p.provider = chunk.model, chunk.provider
                    if chunk.done:
                        p.tokens_in, p.tokens_out, p.cost_usd = chunk.tokens_in, chunk.tokens_out, chunk.estimated_cost_usd
                        p.metadata["fallback_used"] = chunk.fallback_used
                        continue
                    if "first_token" not in p.timings:
                        p.track("first_token", t)
                    safe = guard.feed(chunk.text)
                    if guard.tripped:
                        break  # stop reading the model: the answer is blocked
                    if safe:
                        p.parts.append(safe)
                        yield ChatEvent("token", {"text": safe})
            finished = True
        finally:
            if not finished and not guard.tripped:
                # Stopped mid-answer (Stop button / closed tab): the saved partial answer keeps
                # any text that was still held back.
                p.parts.append(guard.release())
        tail = guard.flush()
        if tail:
            p.parts.append(tail)
            yield ChatEvent("token", {"text": tail})
        p.track("generate", t)
        if guard.tripped:
            async for event in self._blocked(turn, p, len(guard.text)):
                yield event
            return

        result = process_citations("".join(p.parts), built.sources)
        yield self._citations_event(result)
        await self._save(turn, p, "complete", result)
        yield self._done_event(p, "complete", cache_hit=False, uncited=result.uncited)

        if use_cache and self.cache is not None and understanding.vector is not None and understanding.embedding_model and should_cache(
            status="complete", has_relevant_results=True, uncited=result.uncited, cache_hit=False
        ):
            try:
                await self.cache.store(
                    turn.claims,
                    question=turn.question,
                    standalone_query=understanding.standalone_query,
                    embedding=understanding.vector,
                    embedding_model=understanding.embedding_model,
                    answer=result.text,
                    citations=result.citations,
                    team_ids=turn.team_ids,
                    document_versions=versions,
                    model=p.model,
                    document_ids=turn.document_ids,
                    replace=turn.bypass_cache,
                    language=turn.answer_language,
                )
            except Exception:  # noqa: BLE001  (a cache failure must never fail an answer)
                logger.warning("answer_cache_store_failed", exc_info=True)

    async def _blocked(self, turn: Turn, p: _Progress, answer_chars: int) -> AsyncIterator[ChatEvent]:
        """The canary appeared: replace the answer with a safe message, log a security event."""
        logger.warning("canary_leak conversation=%s model=%s", turn.conversation_id, p.model)
        message = safe_message(turn.answer_language)
        p.parts = [message]
        p.sources = []
        p.metadata["security"] = {"blocked": "canary_leak"}
        if self.events is not None:
            await self.events.record("canary_leak", turn.claims, {
                "conversation_id": str(turn.conversation_id), "message_id": str(turn.assistant_message_id),
                "model": p.model, "answer_chars": answer_chars, "flagged_sources": p.metadata.get("flagged_sources", []),
            })
        result = CitationResult(text=message, citations=[], mapping={}, invalid=[], uncited=False)
        yield self._citations_event(result)  # the client replaces the streamed text with this
        await self._save(turn, p, "complete", result)
        yield self._done_event(p, "complete", cache_hit=False, uncited=False)

    async def _lookup(self, turn: Turn, u: QueryUnderstanding) -> tuple[CacheHit | None, LookupReport]:
        assert self.cache is not None and u.vector is not None and u.embedding_model is not None
        try:
            return await self.cache.lookup(
                turn.claims, u.vector, turn.team_ids, u.embedding_model, document_ids=turn.document_ids,
                language=turn.answer_language,
            )
        except Exception:  # noqa: BLE001  (no cache is better than no answer)
            logger.warning("answer_cache_lookup_failed", exc_info=True)
            return None, LookupReport()

    async def _serve_cached(self, turn: Turn, p: _Progress, hit: CacheHit) -> AsyncIterator[ChatEvent]:
        entry = hit.entry
        p.model = entry.model
        p.metadata.update(cache_hit=True, cache={
            **p.metadata.get("cache", {}), "entry_id": str(entry.id), "similarity": round(hit.similarity, 4),
            "cached_question": entry.question,
        })
        yield ChatEvent("sources", {"kind": "sources", "sources": [c.model_dump(mode="json") for c in entry.citations]})
        for i in range(0, len(entry.answer), CACHED_PIECE_CHARS):
            piece = entry.answer[i : i + CACHED_PIECE_CHARS]
            p.parts.append(piece)
            yield ChatEvent("token", {"text": piece})
            await asyncio.sleep(0)  # let a Stop be noticed between pieces
        result = CitationResult(
            text=entry.answer, citations=entry.citations, mapping={c.n: c.n for c in entry.citations},
            invalid=[], uncited=False,
        )
        yield self._citations_event(result)
        await self._save(turn, p, "complete", result, cache_hit=True)
        yield self._done_event(p, "complete", cache_hit=True, uncited=False)

    async def _not_found(self, turn: Turn, p: _Progress, search: SearchResponse) -> AsyncIterator[ChatEvent]:
        """No answer-LLM call: the reranker already judged that nothing answers the question."""
        related = [
            citation_for(source_from_result(i, r), i)
            for i, r in enumerate(search.results[: self.config.related_count], start=1)
        ]
        p.metadata["related"] = [c.model_dump(mode="json") for c in related]
        yield ChatEvent("sources", {"kind": "related", "sources": p.metadata["related"]})
        message = not_found_message(turn.question, turn.answer_language)
        p.parts.append(message)
        yield ChatEvent("token", {"text": message})
        result = CitationResult(text=message, citations=[], mapping={}, invalid=[], uncited=False)
        yield self._citations_event(result)
        await self._save(turn, p, "not_found", result)
        yield self._done_event(p, "not_found", cache_hit=False, uncited=False)

    async def _auto_title(self, turn: Turn, answer: str) -> str | None:
        """A short title from the "fast" model chain. Any failure keeps the trimmed question."""
        messages = [
            ChatMessage(role="system", content=AUTO_TITLE_PROMPT),
            ChatMessage(role="user", content=f"질문: {turn.question}\n답변: {strip_citations(answer)[:600]}"),
        ]
        try:
            with anyio.fail_after(AUTO_TITLE_TIMEOUT_S):
                response = await self.gateway.generate(messages, task="fast", temperature=0.2, max_tokens=40)
            title = clean_title(response.text)
            if not title:
                return None
            await self.store.rename_conversation(turn.claims, turn.conversation_id, title)
            return title
        except Exception:  # noqa: BLE001  (a title is a nice-to-have)
            logger.warning("auto_title_failed conversation=%s", turn.conversation_id, exc_info=True)
            return None

    # ---- events + saving ---------------------------------------------------------------

    @staticmethod
    def _citations_event(result: CitationResult) -> ChatEvent:
        return ChatEvent("citations", {
            "content": result.text,
            "citations": [c.model_dump(mode="json") for c in result.citations],
            "mapping": {str(k): v for k, v in result.mapping.items()},
            "uncited": result.uncited,
        })

    @staticmethod
    def _done_event(p: _Progress, status: MessageStatus, *, cache_hit: bool, uncited: bool) -> ChatEvent:
        usage = summarize_usage(p.usage.calls if p.usage else [])
        return ChatEvent("done", {
            "status": status,
            "model": p.model,
            "provider": p.provider,
            "cache_hit": cache_hit,
            "uncited": uncited,
            "answer_language": p.metadata.get("answer_language"),
            # TOTAL of the whole request (rewrite + embed + rerank + answer ...), see `usage.by_task`
            "tokens_in": usage.tokens_in,
            "tokens_out": usage.tokens_out,
            "cost_usd": round(usage.cost_usd, 8),
            "usage": usage.as_dict(),
            "latency_ms": p.timings.get("total", p.elapsed_ms),
            "timings_ms": p.timings,
        })

    async def _save(
        self,
        turn: Turn,
        p: _Progress,
        status: MessageStatus,
        result: CitationResult | None = None,
        *,
        cache_hit: bool = False,
    ) -> None:
        if p.saved:
            return
        p.saved = True  # set first: a failing save must not be retried by the `finally`
        p.track("total", p.started)
        if result is None:  # stopped / error: still parse what was written so far
            result = process_citations("".join(p.parts), p.sources)
        usage = summarize_usage(p.usage.calls if p.usage else [])
        p.metadata.update(
            status=status, timings_ms=p.timings, uncited=result.uncited if status == "complete" else False,
            invalid_citations=result.invalid, cache_hit=cache_hit,
            # Step 13: for the dashboard (team filter, joining llm_calls by request_id, cost breakdown)
            request_id=get_request_id(),
            team_ids=[str(t) for t in turn.team_ids],
            usage=usage.as_dict(),
            answer_call={"tokens_in": p.tokens_in, "tokens_out": p.tokens_out, "cost_usd": p.cost_usd},
        )
        record = AssistantRecord(
            id=turn.assistant_message_id,
            content=result.text,
            status=status,
            citations=list(result.citations),
            model=p.model,
            provider=p.provider,
            # The message stores the TOTAL of its request, not only the answer model's share.
            tokens_in=usage.tokens_in,
            tokens_out=usage.tokens_out,
            latency_ms=p.timings["total"],
            cost_usd=round(usage.cost_usd, 8),
            cache_hit=cache_hit,
            metadata=p.metadata,
        )
        try:
            await self.store.add_assistant_message(turn.claims, turn.conversation_id, record)
        except Exception:  # noqa: BLE001
            logger.exception("answer_save_failed message=%s status=%s", turn.assistant_message_id, status)
