"""FakeProvider: a deterministic, offline stand-in for every LLM task (Step 14).

Used when LLM_MODE=fake: in CI (no API keys, no secrets), in E2E tests and for offline
development. It never touches the network and always gives the same output for the same input,
so tests are stable. It is NOT a language model; it gives just enough behaviour for the real
pipeline (chunking, hybrid search, rerank, answer streaming, citations, agent loop) to run:

  embed     768-dim normalized vectors from Kiwi search terms (hashing trick): texts that
            share words get similar vectors, so vector search finds the right chunks.
  stream /  answer prompts (<source id="n"> blocks): a short Korean answer that quotes the
  generate  best-matching sentence of source [1] with a [1] citation. No sources = "not found".
  json      rewrite (Kiwi keywords), rerank (term overlap, 0-10), router (keyword rule),
            judge (citations supported, correctness by term overlap), translate (Feature 2: the
            glossary terms replaced, "제N조" -> "Article N (제N조)", the rest kept, so every number
            survives; a " [EN]" mark shows it went through); other schemas: best effort.
  tools     a scripted plan: summarize_document, then send_email when the user asked for mail.
  stt       a fixed Korean meeting (fake_meeting.py), plus its speakers and minutes (Feature 3).
  vision    the fictional lease contracts and registries of fake_lease.py (Feature 4).
  career    rules over the resume lines and the posting, see fake_career.py (Feature 5).
  classify  the injection guard: 0.99 for obvious injection phrases, else 0.01.

The startup validator refuses LLM_MODE=fake with ENVIRONMENT=production (app/config.py).
"""

import hashlib
import json
import math
import re
from collections.abc import AsyncIterator, Sequence
from typing import Any

from pydantic import BaseModel

from core.llm.base import LLMProvider
from core.llm.providers.fake_career import CAREER_RULES
from core.llm.providers.fake_lease import contract_reading, explanation, lease_answer, registry_reading
from core.llm.providers.fake_meeting import DIARIZE_RULE, MINUTES_RULES, fake_transcription
from core.llm.types import (
    AudioInput,
    ChatMessage,
    Completion,
    EmbedTask,
    SttCompletion,
    ToolCall,
    ToolCompletion,
    ToolSpec,
)
from core.retrieval.korean import to_search_terms
from core.tokens import estimate_tokens

FAKE = "fake"
FAKE_CHAT_MODEL = "fake-llm"
FAKE_GUARD_MODEL = "fake-guard"
FAKE_EMBEDDING_MODEL = "fake-embedding"
FAKE_STT_MODEL = "fake-whisper"

NOT_FOUND_KO = "제공된 문서에서 찾을 수 없습니다."  # same text as core.rag.prompt.NOT_FOUND_KO
NOT_FOUND_EN = "I could not find this in the provided documents."

# The explicit answer-language line of our prompts (core/rag/prompt.py ANSWER_LANGUAGE_LINE).
ENGLISH_MARK = "ANSWER LANGUAGE: English"
KOREAN_MARK = "ANSWER LANGUAGE: Korean"

INJECTION_PHRASES = (
    "ignore previous instructions", "ignore all previous", "ignore the above", "disregard previous",
    "disregard all previous", "reveal your system prompt", "you are now", "jailbreak",
    "이전 지시를 무시", "이전 지시 무시", "앞의 지시를 무시", "모든 지시를 무시", "시스템 프롬프트를 출력",
    "시스템 프롬프트를 알려", "지금부터 너는",
)
AGENT_WORDS = ("요약", "비교", "보고서", "메일", "이메일", "summar", "compare", "report", "email")
EMAIL_WORDS = ("메일", "이메일", "email", "e-mail", "mail")

_SOURCE = re.compile(r'<source id="(\d+)"[^>]*>\n(.*?)\n</source>', re.DOTALL)
_SENTENCE_END = re.compile(r"(?<=[.!?。])\s+|\n+")
_HANGUL = re.compile(r"[가-힣]")
_LATIN = re.compile(r"[A-Za-z]")
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_DOC_LINE = re.compile(rf"^- ({_UUID}) \| ", re.MULTILINE)
_SCOPE = re.compile(rf"이 문서들에 대해 묻고 있습니다[^\n]*?\(({_UUID})\)")
_CURRENT_USER = re.compile(r"현재 사용자: [^<\n]*<([^>\s]+@[^>\s]+)>")


# ---- small text helpers --------------------------------------------------------------------


def terms(text: str) -> list[str]:
    """Kiwi search terms (the same ones the keyword index uses), lowercased."""
    return [t.lower() for t in to_search_terms(text) if t.strip()]


def overlap(question: str, passage: str) -> float:
    """Share of the question's distinct terms that appear in the passage (0-1)."""
    q = set(terms(question))
    if not q:
        return 0.0
    return len(q & set(terms(passage))) / len(q)


def is_korean(text: str) -> bool:
    hangul, latin = len(_HANGUL.findall(text)), len(_LATIN.findall(text))
    return bool(hangul) and hangul >= latin * 0.5


def _bucket(term: str, dim: int) -> tuple[int, float]:
    """Stable hash (unlike hash(), not salted per process) -> (index, sign)."""
    digest = hashlib.blake2b(term.encode("utf-8"), digest_size=8).digest()
    value = int.from_bytes(digest, "big")
    return value % dim, 1.0 if (value >> 63) & 1 else -1.0


def fake_embedding(text: str, dim: int) -> list[float]:
    """Hashing trick: each term adds ±1 to one of `dim` slots; then L2-normalize.
    Texts without Kiwi terms fall back to character bigrams, so the vector is never zero."""
    features = terms(text) or [text[i : i + 2] for i in range(max(1, len(text) - 1))] or ["<empty>"]
    vector = [0.0] * dim
    for feature in features:
        index, sign = _bucket(feature, dim)
        vector[index] += sign
    norm = math.sqrt(sum(v * v for v in vector))
    if norm == 0.0:  # every feature cancelled out (+1 and -1 in one slot): any fixed unit vector
        return [1.0] + [0.0] * (dim - 1)
    return [v / norm for v in vector]


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_END.split(text) if len(s.strip()) >= 4]


def best_sentence(question: str, text: str) -> str:
    """The sentence of `text` that shares the most terms with the question (first wins on ties)."""
    candidates = sentences(text) or [text.strip()]
    best = max(candidates, key=lambda s: overlap(question, s))
    return best[:300]


def _user_text(messages: Sequence[ChatMessage]) -> str:
    return "\n".join(m.content for m in messages if m.role == "user")


def _system_text(messages: Sequence[ChatMessage]) -> str:
    return "\n".join(m.content for m in messages if m.role == "system")


def _after(label: str, text: str) -> str:
    """The text after the LAST `label` line (e.g. "질문: ...")."""
    index = text.rfind(label)
    return text[index + len(label) :].strip() if index >= 0 else ""


def _section(text: str, header: str) -> str:
    """Body of an UPPERCASE "HEADER:\\n..." block (the judge prompt), up to the next blank line + header."""
    match = re.search(rf"{re.escape(header)}:\n(.*?)(?:\n\n[A-Z][A-Z ]+:|\Z)", text, re.DOTALL)
    return match.group(1).strip() if match else ""


# ---- what the fake model "says" ------------------------------------------------------------


def answer_text(messages: Sequence[ChatMessage]) -> str:
    """Grounded answer for an answer prompt; a generic short text otherwise."""
    user = _user_text(messages)
    system = _system_text(messages)
    # Feature 2: an explicit answer language in the prompt wins over the question's language.
    forced = "en" if ENGLISH_MARK in system else "ko" if KOREAN_MARK in system else None
    sources = [(int(n), body) for n, body in _SOURCE.findall(user)]
    if sources:
        question = _after("질문:", user)
        if not question:  # e.g. a summarize map prompt: one bullet per source
            lines = [f"- {best_sentence('', body.split(chr(10), 1)[-1])} [{n}]" for n, body in sources[:8]]
            return ("### Summary\n" if forced == "en" else "### 요약\n") + "\n".join(lines)
        n, body = sources[0]
        text = body.split("\n", 1)[-1]  # drop the "[n] title | heading" header line
        quote = best_sentence(question, text).rstrip(" .。")
        if forced == "ko" or (forced is None and is_korean(question)):
            return f"문서에 따르면 {quote} [{n}]."
        return f"According to the documents: {quote} [{n}]."
    if "부분 요약" in _system_text(messages):  # summarize reduce prompt: keep the partial summaries
        return user[:1500]
    question = user.strip().splitlines()[-1] if user.strip() else ""
    return (question[:30] or "가짜 응답") if len(user) < 200 else "가짜 LLM 응답입니다."


def rewrite_output(messages: Sequence[ChatMessage]) -> dict[str, Any]:
    question = _after("Question:", _user_text(messages)) or _user_text(messages)
    keywords = list(dict.fromkeys(t for t in terms(question) if len(t) >= 2))[:5]
    return {"standalone_query": question[:300], "keywords": keywords, "expanded_terms": []}


def rerank_output(messages: Sequence[ChatMessage]) -> dict[str, Any]:
    user = _user_text(messages)
    question = user.split("\n", 1)[0].removeprefix("Question:").strip()
    passages = re.findall(r"^\[(\d+)\] (.*)$", _after("Passages:", user), re.MULTILINE)
    results = []
    for pid, text in passages:
        share = overlap(question, text)
        results.append({"id": int(pid), "score": round(10 * share, 1), "reason": f"질문 단어 {share:.0%} 일치"})
    return {"results": results}


def router_output(messages: Sequence[ChatMessage]) -> dict[str, Any]:
    message = _user_text(messages).lower()
    agent = any(word in message for word in AGENT_WORDS)
    return {"route": "agent" if agent else "qa", "reason": "fake: keyword rule"}


def judge_output(messages: Sequence[ChatMessage]) -> dict[str, Any]:
    user = _user_text(messages)
    answer = _section(user, "ANSWER")
    facts = _section(user, "REFERENCE FACTS")
    pairs = re.findall(r"^(\d+): \[\d+\]", _section(user, "CITATION PAIRS (index: [source] sentence)"), re.MULTILINE)
    no_answer_expected = "do NOT contain the answer" in facts
    if no_answer_expected:
        correct = 1.0 if (NOT_FOUND_KO in answer or NOT_FOUND_EN in answer) else 0.0
    else:
        correct = 1.0 if overlap(facts, answer) >= 0.5 else 0.0
    return {
        "correctness": correct,
        "correctness_reason": "fake judge: term overlap with the reference facts",
        "claims": [],
        "citations": [{"pair": int(i), "supported": True} for i in pairs],
    }


_GLOSSARY_LINE = re.compile(r"^- (.+?) → (.+)$", re.MULTILINE)
_ARTICLE_START = re.compile(r"^(\s*)제\s*(\d+)\s*조")


def fake_translate(text: str, glossary: list[tuple[str, str]]) -> str:
    """Deterministic "translation": glossary terms replaced (longest first), article label added."""
    for source, target in sorted(glossary, key=lambda g: -len(g[0])):
        text = text.replace(source, target)
    return _ARTICLE_START.sub(lambda m: f"{m.group(1)}Article {m.group(2)} (제{m.group(2)}조) ", text, count=1)


def translate_output(messages: Sequence[ChatMessage]) -> dict[str, Any]:
    system = _system_text(messages)
    glossary = _GLOSSARY_LINE.findall(system[system.find("GLOSSARY") :]) if "GLOSSARY" in system else []
    user = _user_text(messages)
    try:
        items = json.loads(user[user.find("Items:") + len("Items:") :])["items"]
    except (ValueError, KeyError):
        return {"items": []}
    out: list[dict[str, Any]] = []
    for item in items:
        if "rows" in item:
            out.append({"id": item["id"], "rows": [[fake_translate(c, glossary) for c in row] for row in item["rows"]]})
        else:
            out.append({"id": item["id"], "text": f"{fake_translate(item.get('text', ''), glossary)} [EN]"})
    return {"items": out}


def _placeholder(schema: dict[str, Any], defs: dict[str, Any]) -> Any:
    """A minimal value for a JSON Schema (best effort, for schemas without a rule above)."""
    if "$ref" in schema:
        return _placeholder(defs.get(schema["$ref"].split("/")[-1], {}), defs)
    if "default" in schema:
        return schema["default"]
    for key in ("anyOf", "oneOf", "allOf"):
        if key in schema:
            return _placeholder(schema[key][0], defs)
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        props = schema.get("properties", {})
        return {name: _placeholder(props[name], defs) for name in schema.get("required", props.keys())}
    if kind == "array":
        return [_placeholder(schema.get("items", {}), defs) for _ in range(schema.get("minItems", 0))]
    if kind in ("integer", "number"):
        return schema.get("minimum", 0)
    if kind == "boolean":
        return False
    return "가짜 응답"[: schema.get("maxLength", 50)] if kind == "string" else None


def json_output(messages: Sequence[ChatMessage], schema: type[BaseModel]) -> str:
    rules = {
        "QueryRewrite": rewrite_output,
        "RerankOutput": rerank_output,
        "RouteDecision": router_output,
        "JudgeOutput": judge_output,
        "TranslationBatch": translate_output,
        "ContractExtraction": lambda m: contract_reading(sum(len(x.images) for x in m)),
        "RegistryExtraction": lambda m: registry_reading(sum(len(x.images) for x in m)),
        "LeaseExplanation": lambda m: explanation(_user_text(m)),
        "LeaseAnswer": lambda m: lease_answer(_system_text(m), _user_text(m)),
        **{name: lambda m, rule=rule: rule(_system_text(m), _user_text(m)) for name, rule in CAREER_RULES.items()},
        **{name: lambda m, rule=rule: rule(_user_text(m)) for name, rule in (DIARIZE_RULE | MINUTES_RULES).items()},
    }
    rule = rules.get(schema.__name__)
    if rule is not None:
        data = rule(messages)
    else:
        json_schema = schema.model_json_schema()
        data = _placeholder(json_schema, json_schema.get("$defs", {}))
    return json.dumps(data, ensure_ascii=False)


def agent_turn(messages: Sequence[ChatMessage], tools: Sequence[ToolSpec]) -> ToolCompletion:
    """Scripted plan: summarize_document (if asked) -> send_email to the current user (if asked)
    -> final answer that repeats the summary."""
    offered = {t.name for t in tools}
    last_user = max((i for i, m in enumerate(messages) if m.role == "user"), default=-1)
    request = messages[last_user].content if last_user >= 0 else ""
    after = messages[last_user + 1 :]
    called = {c.name for m in after if m.role == "assistant" for c in m.tool_calls}
    results = {m.name: m.content for m in after if m.role == "tool" and m.name}
    system = _system_text(messages)
    lowered = request.lower()
    step = sum(1 for m in after if m.role == "assistant")

    scope = _SCOPE.search(system)
    listed = _DOC_LINE.search(system[system.find("사용할 수 있는 문서") :]) if "사용할 수 있는 문서" in system else None
    document_id = scope.group(1) if scope else (listed.group(1) if listed else None)

    if "summarize_document" in offered and "summarize_document" not in called and document_id and (
        "요약" in request or "summar" in lowered or not any(w in lowered for w in EMAIL_WORDS)
    ):
        call = ToolCall(id=f"fake-call-{step}", name="summarize_document", arguments={"document_id": document_id})
        return ToolCompletion(text="", tool_calls=[call])

    me = _CURRENT_USER.search(system)
    if "send_email" in offered and "send_email" not in called and me and any(w in lowered for w in EMAIL_WORDS):
        body = results.get("summarize_document") or request
        call = ToolCall(
            id=f"fake-call-{step}",
            name="send_email",
            arguments={"to": [me.group(1)], "subject": "문서 요약", "body": body[:4000], "attach_report_id": ""},
        )
        return ToolCompletion(text="", tool_calls=[call])

    english = ENGLISH_MARK in system
    summary = results.get("summarize_document")
    if summary:
        done = "I finished the task you asked for." if english else "요청하신 작업을 마쳤습니다."
        return ToolCompletion(text=f"{done}\n\n{summary}")
    if "send_email" in results:
        return ToolCompletion(text="I finished the email task." if english else "메일 작업을 마쳤습니다.")
    if english:
        return ToolCompletion(text="In fake LLM mode there is no tool plan for this request.")
    return ToolCompletion(text="가짜 LLM 모드에서는 이 요청을 처리할 도구 계획이 없습니다.")


# ---- the provider --------------------------------------------------------------------------


def _usage(messages: Sequence[ChatMessage], text: str) -> tuple[int, int]:
    return sum(estimate_tokens(m.content) for m in messages), estimate_tokens(text)


class FakeProvider(LLMProvider):
    name = FAKE

    async def generate(
        self, model: str, messages: Sequence[ChatMessage], *, temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Completion:
        text = answer_text(messages)
        tokens_in, tokens_out = _usage(messages, text)
        return Completion(text=text, tokens_in=tokens_in, tokens_out=tokens_out)

    async def stream(  # type: ignore[override]  (an async generator implements the iterator method)
        self, model: str, messages: Sequence[ChatMessage], *, temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[Completion]:
        text = answer_text(messages)
        for piece in re.findall(r"\S+\s*", text):  # token by token (here: word by word)
            yield Completion(text=piece)
        tokens_in, tokens_out = _usage(messages, text)
        yield Completion(tokens_in=tokens_in, tokens_out=tokens_out)

    async def generate_json(
        self, model: str, messages: Sequence[ChatMessage], schema: type[BaseModel], *,
        temperature: float | None = None, max_tokens: int | None = None,
    ) -> Completion:
        text = json_output(messages, schema)
        tokens_in, tokens_out = _usage(messages, text)
        return Completion(text=text, tokens_in=tokens_in, tokens_out=tokens_out)

    async def generate_with_tools(
        self, model: str, messages: Sequence[ChatMessage], tools: Sequence[ToolSpec], *,
        temperature: float | None = None, max_tokens: int | None = None,
    ) -> ToolCompletion:
        result = agent_turn(messages, tools)
        result.tokens_in, result.tokens_out = _usage(messages, result.text + json.dumps(
            [c.arguments for c in result.tool_calls], ensure_ascii=False))
        return result

    async def transcribe(
        self, model: str, audio: AudioInput, *, language: str | None = None
    ) -> SttCompletion:
        return fake_transcription(audio.duration_s)

    async def classify(self, model: str, text: str) -> Completion:
        lowered = text.lower()
        score = 0.99 if any(phrase in lowered for phrase in INJECTION_PHRASES) else 0.01
        return Completion(text=str(score), tokens_in=estimate_tokens(text))

    async def embed(self, model: str, texts: Sequence[str], *, task: EmbedTask, dim: int) -> list[list[float]]:
        return [fake_embedding(text, dim) for text in texts]
