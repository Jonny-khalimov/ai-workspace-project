"""HR glossary: fixed translations for Korean HR terms, applied the same way in every batch.

Only the terms that occur in a batch are put into its prompt (short prompts), longest first, so
"연차휴가" wins over "연차". Company terms (added by admins) override built-in ones. After the
translation we check that each glossary term's translation is really there; a miss triggers the
single retry (see service.py).
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

# Korean -> target language. Targets keep digits ("4 major ..."), so number protection still holds.
HR_GLOSSARY: dict[str, dict[str, str]] = {
    "en": {
        "연차휴가": "annual paid leave",
        "연차": "annual leave",
        "취업규칙": "Rules of Employment",
        "경조사휴가": "family event leave",
        "통상임금": "ordinary wage",
        "평균임금": "average wage",
        "4대보험": "4 major social insurances",
        "수습": "probation",
        "시말서": "written statement of explanation",
        "퇴직금": "severance pay",
        "주휴수당": "weekly holiday allowance",
        "주휴일": "weekly paid holiday",
        "유급휴가": "paid leave",
        "무급휴가": "unpaid leave",
        "병가": "sick leave",
        "육아휴직": "parental leave",
        "출산전후휴가": "maternity leave",
        "배우자 출산휴가": "paternity leave",
        "연장근무": "overtime work",
        "연장근로": "overtime work",
        "야간근로": "night work",
        "휴일근로": "holiday work",
        "휴게시간": "break time",
        "근로계약": "employment contract",
        "근로기준법": "Labor Standards Act",
        "근속연수": "years of service",
        "징계": "disciplinary action",
        "직장 내 괴롭힘": "workplace harassment",
        "성희롱": "sexual harassment",
        "부서장": "department head",
        "법인카드": "corporate card",
        "상여금": "bonus",
        "기본급": "base salary",
    },
}


@dataclass(frozen=True)
class GlossaryTerm:
    source: str
    target: str
    company: bool = False  # added by an admin of the company


class Glossary:
    def __init__(self, terms: Iterable[GlossaryTerm]) -> None:
        # Longest source first: "연차휴가" must be matched before "연차".
        unique = {t.source: t for t in terms if t.source.strip() and t.target.strip()}
        self.terms = sorted(unique.values(), key=lambda t: (-len(t.source), t.source))

    @classmethod
    def for_language(cls, code: str, company_terms: Mapping[str, str] | None = None) -> "Glossary":
        built_in = [GlossaryTerm(s, t) for s, t in HR_GLOSSARY.get(code, {}).items()]
        company = [GlossaryTerm(s.strip(), t.strip(), company=True) for s, t in (company_terms or {}).items()]
        merged = {t.source: t for t in built_in} | {t.source: t for t in company}  # company wins
        return cls(merged.values())

    def find(self, text: str) -> list[GlossaryTerm]:
        """Terms that occur in `text`, non-overlapping, longest match first ("연차휴가" hides "연차")."""
        found: list[GlossaryTerm] = []
        taken = [False] * len(text)
        for term in self.terms:
            start = text.find(term.source)
            hit = False
            while start >= 0:
                end = start + len(term.source)
                if not any(taken[start:end]):
                    taken[start:end] = [True] * (end - start)
                    hit = True
                start = text.find(term.source, end)
            if hit:
                found.append(term)
        return found

    @staticmethod
    def prompt_lines(terms: Iterable[GlossaryTerm]) -> str:
        return "\n".join(f"- {t.source} → {t.target}" for t in terms)

    def missing(self, source: str, translation: str) -> list[str]:
        """Glossary terms of `source` whose translation does not appear in `translation`."""
        lowered = translation.lower()
        return [t.source for t in self.find(source) if t.target.lower() not in lowered]
