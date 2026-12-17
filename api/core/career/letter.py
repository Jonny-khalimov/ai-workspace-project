"""자기소개서: split into its items, count characters, feedback and rewrites.

A rewrite may only use what the person wrote (letter, resume). `facts.invented` checks each one, and a
rewrite with a new company, number, award or skill is thrown away: the feedback is shown without it.
"""

import logging
import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field

from core.career.facts import invented
from core.career.reading import DATA_RULE, ask_json
from core.career.schemas import Text
from core.llm.errors import LLMError
from core.llm.gateway import LLMGateway

logger = logging.getLogger(__name__)

type ItemKind = Literal["motivation", "growth", "competency", "aspiration", "personality", "other"]
COMMON_LIMITS = (500, 1000)
MAX_ITEMS = 8

KIND_LABELS: dict[ItemKind, Text] = {
    "motivation": Text(ko="지원동기", en="Why this company (지원동기)"),
    "growth": Text(ko="성장과정", en="Background (성장과정)"),
    "competency": Text(ko="직무역량", en="Job skills (직무역량)"),
    "aspiration": Text(ko="입사 후 포부", en="Goals after joining (입사 후 포부)"),
    "personality": Text(ko="성격의 장단점", en="Strengths and weaknesses (성격의 장단점)"),
    "other": Text(ko="기타 문항", en="Other item (기타)"),
}
_KINDS: tuple[tuple[ItemKind, re.Pattern[str]], ...] = (
    ("aspiration", re.compile(r"입사\s*후|포부|장래\s*(?:계획|희망)|career goals?|after joining", re.I)),
    ("motivation", re.compile(r"지원\s*(?:동기|이유|하게\s*된)|motivation|why (?:do you|this|us|join)", re.I)),
    ("growth", re.compile(r"성장\s*(?:과정|배경)|background", re.I)),
    ("personality", re.compile(r"성격|장\s*[·,/]?\s*단점|strengths? and weakness", re.I)),
    ("competency", re.compile(r"직무\s*(?:역량|능력|경험|관련)|핵심\s*역량|강점|역량|job skills|competenc", re.I)),
)
_LIMIT = re.compile(r"(\d{3,4})\s*자|(\d{3,4})\s*(?:characters|chars)", re.I)
_MARK = re.compile(r"^\s*(?:\d{1,2}\s*[.)]|[■□▶●◆#【\[<]|Q\d*[.:)])\s*")


class LetterItem(BaseModel):
    id: str
    kind: ItemKind
    title: str
    text: str
    with_spaces: int
    without_spaces: int
    limit: int | None = None  # from the heading: "(500자 이내)"


class ItemFeedback(BaseModel):
    id: str
    good: Text
    improve: Text
    rewrite: str | None = None  # in the language of the letter
    rejected: bool = False  # a rewrite was made but added something new


def count_characters(text: str) -> tuple[int, int]:
    """(with spaces, without spaces). Line breaks are not counted, as on most Korean application sites."""
    one_line = re.sub(r"[\r\n]+", "", text.strip())
    return len(one_line), len(re.sub(r"\s", "", one_line))


def _kind(title: str) -> ItemKind:
    return next((kind for kind, pattern in _KINDS if pattern.search(title)), "other")


def _is_title(line: str) -> bool:
    if len(line) > 80 or re.search(r"(?:습니다|했다|합니다|입니다)\.?$", line):
        return False
    marked = bool(_MARK.match(line))
    return _kind(line) != "other" and (marked or len(line) <= 30 or bool(_LIMIT.search(line))) or (marked and len(line) <= 60)


def split_items(text: str) -> list[LetterItem]:
    """By headings. A letter without any is one item."""
    parts: list[tuple[str, list[str]]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if line and _is_title(line):
            parts.append((line, []))
        elif line and parts:
            parts[-1][1].append(line)
        elif line and not re.fullmatch(r"자기\s*소개서?|cover letter", line, re.I):
            parts.append(("", [line]))
    items = []
    for title, body in parts:
        content = "\n".join(body).strip()
        if not content:
            continue
        limit = _LIMIT.search(title)
        with_spaces, without = count_characters(content)
        clean = _LIMIT.sub("", _MARK.sub("", title))
        clean = re.sub(r"[(\[【<]\s*(?:이내|내외|이상|공백\s*포함)?\s*[)\]】>]|[\]】>]\s*$", "", clean).strip(" :：-")
        items.append(LetterItem(id=f"c{len(items) + 1}", kind=_kind(title), title=clean, text=content, with_spaces=with_spaces,
                                without_spaces=without, limit=int(next(g for g in limit.groups() if g)) if limit else None))
    return items[:MAX_ITEMS]


PROMPT = f"""You help a job seeker improve a 자기소개서 (Korean cover letter). Reply in JSON. {DATA_RULE}
For every item id you were given:
- good_ko, good_en: what already works, 1 or 2 sentences, about THIS text.
- improve_ko, improve_en: the one or two changes that help most for THIS posting, concrete.
- rewrite: a better version in the SAME language as the item, at most as long as the limit, or as the
  original if there is no limit. Use ONLY facts from the ITEM and the RESUME. Never add a company, a product, a number, a date,
  an award, a certificate or a technology that is not there. Where a fact is missing, write a placeholder
  in square brackets, e.g. [구체적 수치 입력] or [프로젝트 이름 입력].
  The posting only tells you what to put first. Never claim a skill or experience that only the posting mentions.
- Never mention age, sex, family, hometown or the name of a school."""


class XItem(BaseModel):
    id: str
    good_ko: str = Field(max_length=600)
    good_en: str = Field(max_length=800)
    improve_ko: str = Field(max_length=800)
    improve_en: str = Field(max_length=1000)
    rewrite: str = Field(max_length=3000)  # required: an optional field is one that a real model leaves out


class LetterFeedback(BaseModel):
    items: list[XItem]


def check_rewrite(rewrite: str, item: LetterItem, sources: Sequence[str]) -> list[str]:
    """Why this rewrite may not be shown. Empty = fine."""
    problems = invented(rewrite, [item.title, item.text, *sources])
    limit = item.limit or None
    if limit and count_characters(rewrite)[0] > limit:
        problems.append(f"longer than {limit}")
    return problems


SECOND_PROMPT = f"""You correct paragraphs of a 자기소개서. Reply in JSON. {DATA_RULE}
Each REWRITE claims something that is not in the ITEM or the RESUME; the problems are listed. For every item id write
the paragraph again in the same language, without those words and without the claims around them. Use ONLY facts
from its ITEM and the RESUME, keep to the limit, and add nothing new."""


class XRewrite(BaseModel):
    id: str
    rewrite: str = Field(max_length=3000)


class LetterRewrites(BaseModel):
    items: list[XRewrite]


async def _second_try(gateway: LLMGateway, found: LetterFeedback, by_id: dict[str, LetterItem], resume: str) -> dict[str, str]:
    """One more call for the rewrites that the guard refused, with the reasons. The guard checks them again."""
    blocks = [f'<item id="{i.id}" limit="{i.limit or ""}" problems="{"; ".join(problems)}">\nITEM: {i.text}\nREWRITE: {x.rewrite}\n</item>'
              for x in found.items if (i := by_id.get(x.id)) and (problems := check_rewrite(x.rewrite, i, [resume]))]
    if not blocks:
        return {}
    try:
        again = await ask_json(gateway, SECOND_PROMPT, f"RESUME:\n{resume}\n\nITEMS:\n" + "\n\n".join(blocks), LetterRewrites, max_tokens=6000)
    except LLMError as exc:
        logger.warning("career_second_try_unavailable error=%s", type(exc).__name__)
        return {}
    return {x.id: x.rewrite for x in again.items}


async def review_letter(gateway: LLMGateway, items: Sequence[LetterItem], resume: str, posting: str) -> list[ItemFeedback]:
    """`resume`, `posting`: masked texts. A rewrite may use the resume, but NOT the posting: what a
    company asks for is not something the person has done."""
    if not items:
        return []
    blocks = "\n\n".join(f'<item id="{i.id}" title="{i.title}" limit="{i.limit or ""}">\n{i.text}\n</item>' for i in items)
    try:
        found = await ask_json(gateway, PROMPT, f"JOB POSTING:\n{posting}\n\nRESUME:\n{resume}\n\nITEMS:\n{blocks}", LetterFeedback,
                               max_tokens=10_000)
    except LLMError as exc:
        logger.warning("career_letter_unavailable error=%s", type(exc).__name__)
        return []
    by_id = {i.id: i for i in items}
    second = await _second_try(gateway, found, by_id, resume)
    result: dict[str, ItemFeedback] = {}
    for x in found.items:
        item = by_id.get(x.id)
        if item is None or x.id in result:
            continue
        rewrite = second.get(x.id, x.rewrite).strip()
        problems = check_rewrite(rewrite, item, [resume]) if rewrite else []
        if problems:
            logger.info("career_rewrite_rejected item=%s reasons=%d", x.id, len(problems))
        result[x.id] = ItemFeedback(id=x.id, good=Text(ko=x.good_ko, en=x.good_en), improve=Text(ko=x.improve_ko, en=x.improve_en),
                                    rewrite=rewrite if rewrite and not problems else None, rejected=bool(problems))
    return [result[i.id] for i in items if i.id in result]
