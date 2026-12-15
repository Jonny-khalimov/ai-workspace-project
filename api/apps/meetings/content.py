"""Minutes + transcript in the shapes that the shared core understands:

  chunks     for search and chat: every chunk knows its meeting and its time in the recording
  document   for translation and for the Word export: headings, paragraphs, lists, one table

Action item texts come from the action_items table, so an edited or ticked item is always current.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from apps.meetings.minutes import Language, Minutes
from core.audio.models import SpokenSegment, clock
from core.ingestion.chunking import Chunk
from core.ingestion.models import Block, BlockType, ParsedDocument
from core.tokens import estimate_tokens

TRANSCRIPT_CHUNK_CHARS = 500

LABELS: dict[Language, dict[str, str]] = {
    "ko": {"overview": "개요", "attendees": "참석자", "agenda": "안건", "discussion": "논의 내용", "decisions": "결정 사항",
           "actions": "액션 아이템", "next": "다음 회의", "owner": "담당자", "task": "할 일", "due": "기한", "status": "상태",
           "open": "진행 중", "done": "완료", "none": "없음", "transcript": "녹취록", "date": "일시", "undecided": "미정",
           "check": "확인 필요"},
    "en": {"overview": "Overview", "attendees": "Attendees", "agenda": "Agenda", "discussion": "Discussion",
           "decisions": "Decisions", "actions": "Action items", "next": "Next meeting", "owner": "Owner", "task": "Task",
           "due": "Due", "status": "Status", "open": "Open", "done": "Done", "none": "None", "transcript": "Transcript",
           "date": "Date", "undecided": "Not set", "check": "please check"},
}


@dataclass(frozen=True)
class ActionRow:
    owner: str | None
    task: str
    due_date: date | None
    done: bool
    refs: Sequence[int]


@dataclass(frozen=True)
class MeetingContent:
    meeting_id: UUID
    title: str
    meeting_date: date
    language: Language
    minutes: Minutes
    actions: Sequence[ActionRow]
    segments: Sequence[SpokenSegment]


def index_title(title: str, meeting_date: date) -> str:
    """Shown as the source name in chat: "회의 12/10 · 마케팅 주간 회의"."""
    return f"회의 {meeting_date.month}/{meeting_date.day} · {title}"


def owner_text(owner: str | None, confirmed: bool, language: Language) -> str | None:
    """The warning goes wherever the minutes go: email, Word, translation, chat."""
    return f"{owner} ({LABELS[language]['check']})" if owner and not confirmed else owner


def action_text(action: ActionRow, language: Language) -> str:
    t = LABELS[language]
    due = action.due_date.isoformat() if action.due_date else t["undecided"]
    state = t["done"] if action.done else t["open"]
    return f"{action.owner or t['undecided']}: {action.task} ({t['due']}: {due}, {state})"


def next_meeting_text(minutes: Minutes) -> str:
    n = minutes.next_meeting
    if n is None:
        return ""
    when = " ".join(x for x in (n.date.isoformat() if n.date else "", n.time or "") if x)
    return f"{when} · {n.text}" if when and n.text else when or n.text


def build_chunks(content: MeetingContent) -> list[Chunk]:
    t = LABELS[content.language]
    title = index_title(content.title, content.meeting_date)
    chunks: list[Chunk] = []

    def add(section: str, text: str, start_s: float | None) -> None:
        if text.strip():
            chunks.append(Chunk(
                content=text, chunk_type="text", heading_path=[title, section], chunk_index=len(chunks),
                char_count=len(text), token_estimate=estimate_tokens(text), meeting_id=str(content.meeting_id),
                meeting_date=content.meeting_date.isoformat(), start_s=start_s,
            ))

    def first_time(refs: Sequence[int]) -> float | None:
        return next((content.segments[r].start for r in sorted(refs) if r < len(content.segments)), None)

    m = content.minutes
    summary = [f"{t['date']}: {content.meeting_date.isoformat()}"]
    if m.attendees:
        summary.append(f"{t['attendees']}: {', '.join(m.attendees)}")
    if m.overview:
        summary.append(m.overview)
    if m.agenda:
        summary.append(f"{t['agenda']}: {', '.join(m.agenda)}")
    add(t["overview"], "\n".join(summary), None)
    for topic in m.discussion:
        add(f"{t['discussion']}: {topic.topic}", "\n".join(f"- {p}" for p in topic.points) or topic.topic,
            first_time(topic.refs))
    for label, lines, refs in (
        ("decisions", [f"- {d.text}" for d in m.decisions], [r for d in m.decisions for r in d.refs]),
        ("actions", [f"- {action_text(a, content.language)}" for a in content.actions],
         [r for a in content.actions for r in a.refs]),
        ("next", [next_meeting_text(m)], m.next_meeting.refs if m.next_meeting else []),
    ):
        add(t[label], "\n".join(x for x in lines if x), first_time(refs))

    group: list[str] = []
    start = 0.0
    for segment in content.segments:
        line = f"[{clock(segment.start)}] {segment.speaker}: {segment.text}"
        if group and sum(map(len, group)) + len(line) > TRANSCRIPT_CHUNK_CHARS:
            add(t["transcript"], "\n".join(group), start)
            group = []
        if not group:
            start = segment.start
        group.append(line)
    if group:
        add(t["transcript"], "\n".join(group), start)
    return chunks


def build_document(content: MeetingContent) -> ParsedDocument:
    """The minutes as document blocks (the transcript is not included)."""
    t = LABELS[content.language]
    blocks: list[Block] = []

    def add(kind: BlockType, text: str) -> None:
        if text.strip():
            blocks.append(Block(type=kind, text=text, order=len(blocks)))

    def section(label: str, lines: Sequence[str], kind: BlockType = "list") -> None:
        add("heading", t[label])
        if lines:
            add(kind, "\n".join(f"- {x}" for x in lines) if kind == "list" else "\n".join(lines))
        else:
            add("paragraph", t["none"])

    m = content.minutes
    add("paragraph", f"{t['date']}: {content.meeting_date.isoformat()}")
    section("overview", [m.overview] if m.overview else [], "paragraph")
    section("attendees", [", ".join(m.attendees)] if m.attendees else [], "paragraph")
    section("agenda", m.agenda)
    add("heading", t["discussion"])
    for topic in m.discussion:
        add("paragraph", topic.topic)
        add("list", "\n".join(f"- {p}" for p in topic.points))
    section("decisions", [d.text for d in m.decisions])
    add("heading", t["actions"])
    if content.actions:
        rows = [[t["owner"], t["task"], t["due"], t["status"]]] + [
            [a.owner or t["undecided"], a.task, a.due_date.isoformat() if a.due_date else t["undecided"],
             t["done"] if a.done else t["open"]]
            for a in content.actions
        ]
        cells = [[c.replace("|", "\\|").replace("\n", " ") for c in row] for row in rows]
        add("table", "\n".join([f"| {' | '.join(cells[0])} |", "| --- | --- | --- | --- |",
                                *(f"| {' | '.join(row)} |" for row in cells[1:])]))
    else:
        add("paragraph", t["none"])
    following = next_meeting_text(m)
    section("next", [following] if following else [], "paragraph")
    # file_type has no meaning here (there is no file); "docx" is what the minutes are exported to.
    return ParsedDocument(title=content.title, file_type="docx", blocks=blocks)
