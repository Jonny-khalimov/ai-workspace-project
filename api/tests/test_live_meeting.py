"""Live: a real recording through the whole meeting pipeline (Groq Whisper + Gemini). Run ONCE:

    MEETING_TEST_AUDIO=~/Desktop/meeting-test/test-meeting.aiff uv run pytest -m live tests/test_live_meeting.py -s

Needs ffmpeg and `supabase start`. Quota per run (short file): 1 speech-to-text call, 1 "who speaks?"
call with audio, 1-2 calls for the minutes, 1 embedding call, plus 1 chat question.
No other API process may use the same database meanwhile: its worker could take the job.
"""

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from app.config import get_settings
from app.main import app
from apps.meetings.dates import seoul_today
from tests.test_documents_integration import SignUp, auth, team_of

pytestmark = pytest.mark.live
settings = get_settings()
AUDIO = Path(os.environ.get("MEETING_TEST_AUDIO", "~/Desktop/meeting-test/test-meeting.aiff")).expanduser()


def clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


@pytest.mark.skipif(shutil.which(settings.ffmpeg_path) is None, reason="ffmpeg is not installed")
@pytest.mark.skipif(not AUDIO.exists(), reason=f"no recording at {AUDIO}")
def test_real_recording_to_minutes(sign_up: SignUp, admin_db: psycopg.Connection[DictRow], tmp_path: Path) -> None:
    # AIFF is not an upload format: convert it the way a user would.
    recording = tmp_path / "recording.m4a"
    subprocess.run([settings.ffmpeg_path, "-v", "error", "-i", str(AUDIO), str(recording)], check=True)  # noqa: S603
    data = recording.read_bytes()
    user = sign_up("Live Meeting Corp")
    with TestClient(app) as client:  # the REAL gateway and the REAL background worker
        created = client.post("/meetings", headers=auth(user), json={
            "title": "테스트 회의", "meeting_date": seoul_today().isoformat(), "team_id": str(team_of(admin_db, user)),
            "consent": True, "audio_format": "m4a", "audio_size": len(data)}).json()
        meeting_id, upload = created["meeting"]["id"], created["upload"]
        try:
            httpx.put(upload["url"], content=data, headers={"Content-Type": upload["content_type"]}).raise_for_status()
            assert client.post(f"/meetings/{meeting_id}/uploaded", headers=auth(user)).status_code == 202
            started = time.monotonic()
            while True:
                meeting = client.get(f"/meetings/{meeting_id}", headers=auth(user)).json()
                if meeting["status"] != "processing" or time.monotonic() - started > 300:
                    break
                time.sleep(1)

            print(f"\n=== {meeting['status']} after {time.monotonic() - started:.0f} s, {meeting['duration_s']:.1f} s of audio, "
                  f"speakers: {meeting['speaker_source']}, error: {meeting['error_code']}\n--- transcript")
            for s in meeting["segments"]:
                print(f"[{clock(s['start_s'])}] {s['speaker_label']}: {s['text']}")
            print("--- minutes\n" + json.dumps((meeting["minutes"] or {}).get("data"), ensure_ascii=False, indent=1))
            print("--- action items")
            for a in meeting["action_items"]:
                print(f"- {a['owner_name']} | {a['task']} | {a['due_date']} | lines {a['segment_refs']}")
            assert meeting["status"] == "ready"
            assert meeting["segments"] and meeting["minutes"]["data"]["overview"]

            answer = client.post("/chat", headers=auth(user), json={
                "message": "이 회의에서 정한 할 일은 무엇인가요?", "document_ids": [meeting["document_id"]]}).text
            final = [json.loads(b.split("data: ", 1)[1]) for b in answer.split("\n\n") if b.startswith("event: citations")][-1]
            print(f"--- chat\n{final['content']}\n" + "\n".join(
                f"[{c['n']}] {c['document_title']} start_s={c['meeting']['start_s']}" for c in final["citations"]))
            assert any(c["meeting"]["meeting_id"] == meeting_id for c in final["citations"])
        finally:
            client.delete(f"/meetings/{meeting_id}", headers=auth(user))
    # The usage rows are written when the app stops.
    print("--- model calls")
    for row in admin_db.execute(
        "select c.task, c.provider, c.model, c.status, c.audio_seconds, c.tokens_in, c.tokens_out, c.latency_ms, c.estimated_cost_usd "
        "from public.llm_calls c join public.profiles p on p.org_id = c.org_id where p.id = %s order by c.created_at",
            (user.user_id,)).fetchall():
        print({k: v for k, v in row.items() if v is not None})
