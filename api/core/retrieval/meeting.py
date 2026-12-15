"""Where in a recording a chunk comes from (Feature 3). Documents have pages, meetings have times."""

from collections.abc import Mapping
from datetime import date
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class MeetingRef(BaseModel):
    """Enough for a citation "회의 12/10 · 12:34" that opens the meeting and plays from there."""

    model_config = ConfigDict(frozen=True)

    meeting_id: UUID
    meeting_date: date
    start_s: float | None = None  # None: the overview belongs to no single moment

    @classmethod
    def from_metadata(cls, metadata: Mapping[str, Any] | None) -> "MeetingRef | None":
        if not metadata or not metadata.get("meeting_id"):
            return None
        return cls(meeting_id=metadata["meeting_id"], meeting_date=metadata["meeting_date"],
                   start_s=metadata.get("start_s"))
