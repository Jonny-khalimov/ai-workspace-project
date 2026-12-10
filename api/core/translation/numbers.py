"""Number protection: every number, date and amount of a source block must appear in its
translation. Checked automatically after each batch (no LLM involved).

Both sides are turned into a SET of canonical numbers and compared:

    source  "숙박비는 1박당 10만 원, 식비는 1식당 1만 2천 원 (2025년 1월 1일, 50퍼센트, ③)"
            -> {1, 100000, 12000, 2025, 50, 3}
    target  "Lodging: up to 100,000 won per night; meals 12,000 won (January 1, 2025, 50%, ③)"
            -> {100000, 1, 12000, 2025, 50, 3}

Korean amounts with 만/천/억 are converted to their value ("1만 2천" = 12000) so "12,000" matches,
English month names count as numbers ("January" = 1) and so do small number words ("two"),
including "per"/"each" for a 1 ("1박당" = "per night").
Extra numbers in the translation are fine (e.g. "Article 10 (제10조)" repeats 10).
"""

import re
import unicodedata
from decimal import Decimal, InvalidOperation

from core.translation.languages import TargetLanguage

_CIRCLED = {chr(0x2460 + i): str(i + 1) for i in range(20)}  # ① .. ⑳
_PLAIN = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
# A Korean amount: number+unit groups, e.g. "10만", "1만 2천", "1억 5천만", "3천". Not "2만큼".
_KO_UNIT_GROUP = r"\d[\d,]*(?:\.\d+)?\s?[억만천백](?![큼들])"
_KO_AMOUNT = re.compile(rf"(?:{_KO_UNIT_GROUP})(?:\s?(?:{_KO_UNIT_GROUP}|[억만](?![큼들])))*(?:\d+(?![\d.,]))?")
_KO_TOKEN = re.compile(r"(\d[\d,]*(?:\.\d+)?)|([억만천백])")
_SMALL = {"천": 1000, "백": 100}
_BIG = {"만": 10_000, "억": 100_000_000}


def canonical(value: Decimal | str) -> str:
    """'1,000' -> '1000', '09' -> '9', '2.50' -> '2.5', '3.0' -> '3'."""
    try:
        number = Decimal(str(value).replace(",", ""))
    except InvalidOperation:
        return str(value)
    if number == number.to_integral_value():
        return str(int(number))
    return format(number.normalize(), "f")


def korean_amount(text: str) -> Decimal:
    """Value of a Korean amount like "1만 2천" (12000) or "5천만" (50000000)."""
    total = Decimal(0)
    section = Decimal(0)
    current: Decimal | None = None
    for match in _KO_TOKEN.finditer(text):
        number, unit = match.groups()
        if number is not None:
            if current is not None:
                section += current
            current = Decimal(number.replace(",", ""))
        elif unit in _SMALL:
            section += (current if current is not None else Decimal(1)) * _SMALL[unit]
            current = None
        else:  # 만 / 억 close a section
            section += current or 0
            total += (section or Decimal(1)) * _BIG[unit]
            section, current = Decimal(0), None
    return total + section + (current or 0)


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text)
    for circled, digit in _CIRCLED.items():  # before NFKC, which would turn ① into a bare 1 too
        text = text.replace(circled, f" {digit} ")
    return unicodedata.normalize("NFKC", text)  # full-width digits -> ASCII


def source_numbers(text: str) -> set[str]:
    """Numbers in a Korean source text."""
    text = _normalize(text)
    found: set[str] = set()

    def amount(match: re.Match[str]) -> str:
        found.add(canonical(korean_amount(match.group(0))))
        return " "

    text = _KO_AMOUNT.sub(amount, text)
    found.update(canonical(m.group(0)) for m in _PLAIN.finditer(text))
    return found


def target_numbers(text: str, language: TargetLanguage) -> set[str]:
    """Numbers in a translation, including the language's number words, month names and
    multipliers ("1.5 million")."""
    text = _normalize(text)
    found: set[str] = set()
    if language.multipliers:
        words = "|".join(sorted(language.multipliers, key=len, reverse=True))
        pattern = re.compile(rf"(\d+(?:,\d{{3}})*(?:\.\d+)?)\s*({words})\b", re.IGNORECASE)

        def multiply(match: re.Match[str]) -> str:
            value = Decimal(match.group(1).replace(",", "")) * language.multipliers[match.group(2).lower()]
            found.add(canonical(value))
            found.add(canonical(match.group(1)))  # "12 thousand" also shows the source's "12"
            return " "

        text = pattern.sub(multiply, text)
    found.update(canonical(m.group(0)) for m in _PLAIN.finditer(text))
    for word in re.findall(r"[^\W\d_]+", text.lower()):
        if word in language.month_names:
            found.add(str(language.month_names[word]))
        elif word in language.number_words:
            found.add(str(language.number_words[word]))
    return found


def missing_numbers(source: str, translation: str, language: TargetLanguage) -> list[str]:
    """Source numbers that do not appear in the translation (sorted, for stable messages)."""
    missing = source_numbers(source) - target_numbers(translation, language)
    return sorted(missing, key=lambda n: (len(n), n))
