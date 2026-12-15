"""API shapes of the meeting assistant."""

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from apps.meetings.minutes import Language, Minutes
from core.audio.models import AudioFormat, SpeakerSource

type MeetingStatus = Literal["uploading", "processing", "ready", "failed"]
type MeetingStage = Literal["queued", "converting", "transcribing", "diarizing", "writing_minutes", "indexing"]


class Participant(BaseModel):
    member_id: UUID | None = None  # None = somebody from outside, only a name
    name: str = Field(min_length=1, max_length=60)

    @field_validator("name")
    @classmethod
    def tidy(cls, value: str) -> str:
        name = " ".join(value.split())
        if not name:
            raise ValueError("empty name")
        return name


class MeetingCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    meeting_date: date
    team_id: UUID  # for a private meeting only an anchor, as with private documents
    private: bool = False
    participants: list[Participant] = Field(default_factory=list, max_length=50)
    consent: bool = False  # "all participants agreed to the recording and AI processing"
    audio_format: AudioFormat
    audio_size: int = Field(gt=0)

    @field_validator("title")
    @classmethod
    def tidy_title(cls, value: str) -> str:
        title = " ".join(value.split())
        if not title:
            raise ValueError("empty title")
        return title


class MeetingOut(BaseModel):
    id: UUID
    team_id: UUID
    private: bool
    title: str
    meeting_date: date
    participants: list[Participant]
    duration_s: float | None
    status: MeetingStatus
    processing_stage: MeetingStage | None
    chunks_total: int
    chunks_done: int
    waiting_until: datetime | None  # paused by a free-tier limit until then
    error_code: str | None
    created_by: UUID | None
    created_by_name: str | None
    can_delete: bool
    created_at: datetime


class UploadTarget(BaseModel):
    """Where the browser PUTs the file: directly to Storage, not through this API."""

    url: str
    content_type: str


class MeetingCreated(BaseModel):
    meeting: MeetingOut
    upload: UploadTarget


class MeetingSettings(BaseModel):
    max_upload_mb: int
    max_minutes: int
    retention_days: int
    formats: list[AudioFormat]


class SegmentOut(BaseModel):
    idx: int
    start_s: float
    end_s: float
    speaker_label: str
    speaker_member_id: UUID | None
    text: str


class MinutesOut(BaseModel):
    version: int
    language: Language
    created_at: datetime
    created_by_name: str | None
    by_ai: bool
    data: Minutes


class MinutesVersion(BaseModel):
    version: int
    created_at: datetime
    created_by_name: str | None
    by_ai: bool


class ActionItemOut(BaseModel):
    id: UUID
    owner_member_id: UUID | None
    owner_name: str | None
    owner_confirmed: bool  # False = taken from a speaker label; sending an owner in a PATCH confirms it
    task: str
    due_date: date | None
    status: Literal["open", "done"]
    segment_refs: list[int]


class MeetingDetail(MeetingOut):
    consent_confirmed_by_name: str | None
    consent_confirmed_at: datetime
    audio_available: bool
    audio_delete_after: datetime
    speaker_source: SpeakerSource | None
    document_id: UUID | None  # the search-index entry: chat and translation use it
    segments: list[SegmentOut]
    minutes: MinutesOut | None
    versions: list[MinutesVersion]
    action_items: list[ActionItemOut]


class AudioUrlOut(BaseModel):
    url: str
    expires_in: int


class SpeakerChange(BaseModel):
    """Rename `label`, or link it to a member. Giving it another speaker's name merges the two."""

    label: str = Field(min_length=1, max_length=60)
    name: str | None = Field(default=None, max_length=60)
    member_id: UUID | None = None


class MinutesSave(BaseModel):
    base_version: int  # the version that was edited; somebody else's newer one is never overwritten
    data: Minutes


class ActionItemFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    owner_member_id: UUID | None = None
    owner_name: str | None = Field(default=None, max_length=100)
    task: str = Field(min_length=1, max_length=500)
    due_date: date | None = None
    status: Literal["open", "done"] = "open"


class ActionItemPatch(BaseModel):
    """Only the fields that were sent are changed."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    owner_member_id: UUID | None = None
    owner_name: str | None = Field(default=None, max_length=100)
    task: str | None = Field(default=None, min_length=1, max_length=500)
    due_date: date | None = None
    status: Literal["open", "done"] | None = None


class PreparedAction(BaseModel):
    """What <ApprovalCard> shows. Nothing is sent before the user approves it."""

    approval: dict[str, Any]
    note: Literal["recipients_cut", "date_guessed"] | None = None
