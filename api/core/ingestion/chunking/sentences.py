"""Korean-aware sentence splitting with kiwipiepy.

A naive split on "." breaks "2018. 9. 4." and "1.5톤" into pieces. Kiwi analyses
morphemes, so it knows "다." ends a sentence but "2018." in a date does not.
"""

import re
import threading
from functools import lru_cache

from kiwipiepy import Kiwi

_lock = threading.Lock()


@lru_cache(maxsize=1)
def _kiwi() -> Kiwi:
    """Loaded once per process (~0.5 s, ~100 MB)."""
    return Kiwi()


def split_sentences(text: str) -> list[str]:
    """Sentences in order, using the ORIGINAL characters (nothing rewritten or dropped)."""
    sentences: list[str] = []
    for line in text.split("\n"):  # a line break is always a boundary
        line = line.strip()
        if not line:
            continue
        with _lock:  # one Kiwi instance shared by worker threads: keep calls one at a time
            parts = _kiwi().split_into_sents(line)
        cuts = _repair_cuts(line, [p.start for p in parts[1:]])
        bounds = [0, *cuts, len(line)]
        pieces = [line[a:b].strip() for a, b in zip(bounds, bounds[1:], strict=False)]
        sentences.extend(p for p in pieces if p)
    return sentences


# A real sentence ends with . ? ! … (or 다/요/까 without a period), maybe followed by closing quotes/brackets.
_ENDS = re.compile(r"(?:[.?!…。]|다|요|까)[\"'”’)\]」』]*$")
_END_INSIDE = re.compile(r"[.?!…。][\"'”’)\]」』]*\s")


def _repair_cuts(line: str, cuts: list[int]) -> list[int]:
    """Make sure every cut comes right after a real sentence end.

    Kiwi is confused by straight quotes: in '…말한다. "부서장"이란 …' it cuts after
    '"부서장"', inside the next sentence. Such a cut is moved back to the last real
    sentence end before it, or dropped if there is none (never cut mid-sentence).
    """
    repaired: list[int] = []
    previous = 0
    for cut in cuts:
        if _ENDS.search(line[previous:cut].rstrip()):
            repaired.append(cut)
            previous = cut
            continue
        better = None
        for match in _END_INSIDE.finditer(line, previous, cut):
            better = match.end()
        if better is not None and better > previous:
            repaired.append(better)
            previous = better
    return repaired
