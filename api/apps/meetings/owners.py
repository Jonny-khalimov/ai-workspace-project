"""Match the person named in an action item ("민수 씨", "김민수 대리님") to an organization member.

Only when it is clear: exactly one member fits. A wrong match would give somebody another person's
task, so in every unclear case the spoken name is kept as plain text and the user picks the member.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

_TITLES = ("인턴", "사원", "주임", "대리", "과장", "차장", "부장", "팀장", "실장", "본부장", "센터장", "이사", "상무", "전무",
           "부사장", "사장", "대표", "매니저", "책임", "선임", "수석", "연구원", "파트장", "프로")


@dataclass(frozen=True)
class Person:
    member_id: UUID | None  # None = a guest, typed as free text when the meeting was created
    name: str


def clean_name(name: str) -> str:
    """"김민수 대리님" -> "김민수". A name that is only a title stays as it is."""
    text = re.sub(r"\s+", " ", name).strip()
    bare = re.sub(rf"\s*(?:{'|'.join(_TITLES)})?\s*(?:님|씨)?$", "", text).strip()
    return bare or text


def match_owner(name: str, participants: Sequence[Person], members: Sequence[Person]) -> Person | None:
    """Participants first: "민수" in this meeting is the Minsu who was there, member or guest."""
    wanted = _key(clean_name(name))
    if len(wanted) < 2 or wanted.startswith("화자"):
        return None
    for people in (participants, members):
        exact = {(p.member_id, p.name): p for p in people if _key(p.name) == wanted}
        if len(exact) == 1:
            return next(iter(exact.values()))
        if exact:
            return None  # two people with the same name
        # A given name without the family name: "민수" -> "김민수" (3 syllables = 1 + 2).
        given = {(p.member_id, p.name): p for p in people if _is_hangul(p.name) and _key(p.name)[1:] == wanted}
        if len(given) == 1:
            return next(iter(given.values()))
        if given:
            return None
    return None


def _key(name: str) -> str:
    return re.sub(r"\s+", "", name).lower()


def _is_hangul(name: str) -> bool:
    return bool(re.fullmatch(r"[가-힣]{2,5}", _key(name)))
