"""The meeting that the FakeProvider "hears" in every recording (LLM_MODE=fake, Feature 3).

Speech-to-text, speakers and minutes are all derived from this one script, so CI and E2E tests see
the same transcript, the same two speakers and the same action items on every run.
"""

import json
import re
from typing import Any

from core.llm.types import SttCompletion, SttSegment

# (start, end, speaker, text)
FAKE_MEETING: tuple[tuple[float, float, str, str], ...] = (
    (0.0, 5.0, "A", "안녕하세요. 12월 마케팅 회의를 시작하겠습니다."),
    (5.5, 11.0, "B", "첫 번째 안건은 신제품 출시 일정입니다."),
    (11.5, 18.0, "A", "출시일은 내년 1월 15일로 결정하겠습니다."),
    (18.5, 25.0, "B", "두 번째 안건은 광고 예산입니다. 예산은 3000만 원이 필요합니다."),
    (25.5, 32.0, "A", "광고 예산은 3000만 원으로 결정하겠습니다."),
    (32.5, 40.0, "A", "김민수 님이 다음 주 금요일까지 예산안을 작성해 주세요."),
    (40.5, 48.0, "B", "이서연 님이 내일까지 거래처 목록을 정리해 주세요."),
    (48.5, 56.0, "A", "다음 회의는 다음 주 월요일 오후 3시에 하겠습니다."),
)

_LINE = re.compile(r"^\[(\d+)\] \(([\d:]+)\) (?:([^:\n]{1,60}): )?(.+)$", re.MULTILINE)
_ACTION = re.compile(r"([가-힣]{2,4}) 님이 (.+?)까지 (.+?)해 주세요")


def fake_transcription(duration_s: float) -> SttCompletion:
    lines = [line for line in FAKE_MEETING if line[0] < duration_s] or [FAKE_MEETING[0]]
    segments = [SttSegment(start=s, end=min(e, max(duration_s, s)), text=t) for s, e, _, t in lines]
    return SttCompletion(text=" ".join(s.text for s in segments), segments=segments, language="korean")


def speaker_runs(user: str) -> dict[str, Any]:
    speakers = {text: speaker for _, _, speaker, text in FAKE_MEETING}
    return {
        "runs": [
            {"first": int(number), "last": int(number), "speaker": speakers.get(text.strip(), "A")}
            for number, _, _, text in _LINE.findall(user)
        ]
    }


def minutes_draft(user: str) -> dict[str, Any]:
    if "PARTIAL MINUTES:" in user:  # the reduce step: glue the parts together
        parts = json.loads(user.split("PARTIAL MINUTES:", 1)[1])
        merged: dict[str, Any] = {key: [x for p in parts for x in p[key]]
                                  for key in ("agenda", "discussion", "decisions", "action_items")}
        return {"overview": " ".join(p["overview"] for p in parts), **merged,
                "next_meeting": next((p["next_meeting"] for p in reversed(parts) if p["next_meeting"]), None)}
    lines = [(int(number), text) for number, _, _, text in _LINE.findall(user)]
    agenda = [(n, m.group(1)) for n, t in lines if (m := re.search(r"안건은 (.+?)입니다", t))]
    actions = [(n, m) for n, t in lines if (m := _ACTION.search(t))]
    following = next(((n, t) for n, t in lines if t.startswith("다음 회의는")), None)
    return {
        "overview": "신제품 출시 일정과 광고 예산을 논의한 회의입니다.",
        "agenda": [topic for _, topic in agenda],
        "discussion": [{"topic": topic, "points": [f"{topic}에 대해 논의했습니다."], "refs": [n]} for n, topic in agenda],
        "decisions": [{"text": t, "refs": [n]} for n, t in lines if "결정" in t],
        "action_items": [{"owner": m.group(1), "task": f"{m.group(3)}하기", "due_text": f"{m.group(2)}까지",
                          "due_date": None, "refs": [n]} for n, m in actions],
        "next_meeting": {"text": following[1], "date": None, "time": "15:00", "refs": [following[0]]}
        if following else None,
    }


DIARIZE_RULE = {"SpeakerRuns": speaker_runs}
MINUTES_RULES = {"MinutesDraft": minutes_draft}
