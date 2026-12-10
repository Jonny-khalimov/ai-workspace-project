"""Target languages. Everything language-specific lives here, so adding one is one entry.

A language says how to label an article ("제10조" -> "Article 10 (제10조)"), which words its
numbers may be written with (number protection reads the translation with these), and the
disclaimer shown on the page and inside downloaded files.
"""

from collections.abc import Callable
from dataclasses import dataclass, field


class UnsupportedLanguageError(ValueError):
    pass


@dataclass(frozen=True)
class TargetLanguage:
    code: str  # ISO 639-1, e.g. "en"
    name: str  # used in prompts and file names, e.g. "English"
    article_label: Callable[[str], str]  # "10" -> "Article 10", "10-2" -> "Article 10-2"
    disclaimer: str
    # Number protection: words the translation may use instead of digits.
    month_names: dict[str, int] = field(default_factory=dict)
    number_words: dict[str, int] = field(default_factory=dict)
    multipliers: dict[str, int] = field(default_factory=dict)  # "thousand" -> 1000


_EN_MONTHS = {
    name: i
    for i, names in enumerate(
        [("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"), ("may",),
         ("june", "jun"), ("july", "jul"), ("august", "aug"), ("september", "sep", "sept"),
         ("october", "oct"), ("november", "nov"), ("december", "dec")],
        start=1,
    )
    for name in names
}
_EN_WORDS = {
    word: i
    for i, word in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
        "fifteen sixteen seventeen eighteen nineteen twenty".split()
    )
} | {"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
# "1박당 / 1식당 / 1회" are naturally translated as "per night / per meal / per instance": these words
# stand for the number 1 (found in real translations: without them such blocks were falsely flagged).
_EN_WORDS |= {"per": 1, "each": 1, "every": 1, "once": 1, "single": 1}

ENGLISH = TargetLanguage(
    code="en",
    name="English",
    article_label=lambda n: f"Article {n}",
    disclaimer="Machine translation for reference only. The Korean original is legally binding.",
    month_names=_EN_MONTHS,
    number_words=_EN_WORDS,
    multipliers={"thousand": 1_000, "million": 1_000_000, "billion": 1_000_000_000},
)

LANGUAGES: dict[str, TargetLanguage] = {ENGLISH.code: ENGLISH}


def get_language(code: str) -> TargetLanguage:
    language = LANGUAGES.get(code)
    if language is None:
        raise UnsupportedLanguageError(f"Unsupported target language '{code}'. Supported: {sorted(LANGUAGES)}")
    return language
