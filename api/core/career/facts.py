"""The fact guard: did a text that the AI wrote add something that the person never said?

`invented(text, sources)` lists what is in the text but not in the sources:
    numbers        "30% 개선" when no 30 was given
    skills         every name in data/skills.json
    other names    companies, products, certificates: Latin words, and Korean proper nouns (Kiwi)
    awards         대상, 최우수상, 1위 ... (checked as words, because they change what a person achieved)

Anything found = the text is not shown. This is strict on purpose: losing a good sentence costs
little, and an invented award in a job application can cost somebody the job.
"""

import re
import unicodedata
from collections.abc import Sequence

from core.career.skills import find_skills, fold
from core.retrieval.korean import get_analyzer
from core.translation.languages import ENGLISH
from core.translation.numbers import source_numbers, target_numbers

PLACEHOLDER = re.compile(r"\[[^\[\]]{1,40}\]")  # "[구체적 수치 입력]": the person fills it in
_LIST_NUMBER = re.compile(r"(?:^|(?<=\s))\d{1,2}[.)](?=\s)", re.M)  # "1) ... 2) ..." counts steps, it claims nothing
_AWARD = re.compile(r"최우수상|우수상|장려상|특별상|대상(?=\s*(?:을|수상|받))|금상|은상|동상|수상|입상|표창|장학금|\d\s*위(?![가-힣])"
                    r"|\b(?:award\w*|prize|winner|won|medal|scholarship|first place|honou?rs?)\b", re.I)
_CERTIFICATE = re.compile(r"[가-힣]{2,12}(?:기사|기능사|산업기사|기술사|자격증|면허)(?![가-힣])")
_ORGANIZATION = re.compile(r"(?:㈜|\(주\)|주식회사)\s*[가-힣A-Za-z0-9]+|[가-힣A-Za-z0-9]+\s*(?:㈜|\(주\))"
                           r"|[가-힣A-Za-z]{2,}(?:전자|은행|그룹|증권|보험|텔레콤|통신|모빌리티|테크|소프트|랩스|시스템즈|네트웍스|커머스|대학교|연구소|연구원|재단|협회)(?![가-힣]{2})")
_LATIN = re.compile(r"[A-Za-z][A-Za-z0-9+#.\-]*[A-Za-z0-9+#]")
# Words that say nothing about the person. They may appear in any advice.
_FREE_LATIN = frozenset("star situation task action result api ui ux it pr cs b2b b2c kpi okr qa poc mvp readme ok vs".split())


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", fold(text))


def _numbers(text: str) -> set[str]:
    return source_numbers(text) | target_numbers(text, ENGLISH)


def _written_numbers(text: str) -> set[str]:
    """Digits and Korean amounts. English number words ("one of the") are not facts."""
    return source_numbers(text)


def _korean_names(text: str) -> set[str]:
    analyzer = get_analyzer()
    with analyzer.lock:
        tokens = analyzer.kiwi.tokenize(text)
    return {t.form for t in tokens if t.tag == "NNP" and len(t.form) >= 2}


def _mostly_english(text: str) -> bool:
    return len(re.findall(r"[A-Za-z]", text)) > 3 * len(re.findall(r"[가-힣]", text))


def _latin_names(text: str) -> set[str]:
    """In a Korean text every Latin word is a name. In an English text only capitalized words
    inside a sentence are."""
    if not _mostly_english(text):
        return {w.lower() for w in _LATIN.findall(text)}
    found = set()
    for sentence in re.split(r"(?<=[.!?:;])\s+|\n", text):
        words = _LATIN.findall(sentence)
        found |= {w.lower() for i, w in enumerate(words) if (i > 0 and w[0].isupper()) or any(c.isupper() for c in w[1:])}
    return found


def invented(text: str, sources: Sequence[str], *, names: bool = True) -> list[str]:
    """What `text` claims without a source. `names=False` checks numbers, skills and awards only
    (advice about learning may name a course site or a tool)."""
    text = _LIST_NUMBER.sub(" ", PLACEHOLDER.sub(" ", unicodedata.normalize("NFC", text)))
    source = unicodedata.normalize("NFC", "\n".join(sources))
    flat = _squash(source)
    problems = [f"number {n}" for n in sorted(_written_numbers(text) - _numbers(source))]
    problems += [f"skill {s}" for s in sorted(find_skills(text) - find_skills(source))]
    for pattern, kind in ((_AWARD, "award"), (_CERTIFICATE, "certificate"), (_ORGANIZATION, "organization")):
        problems += [f"{kind} {m.group(0)}" for m in pattern.finditer(text) if _squash(m.group(0)) not in flat]
    if names:
        latin = {n for n in _latin_names(text) if n not in _FREE_LATIN and _squash(n) not in flat}
        korean = {n for n in _korean_names(text) if _squash(n) not in flat}
        problems += [f"name {n}" for n in sorted(latin | korean)]
    return list(dict.fromkeys(problems))
