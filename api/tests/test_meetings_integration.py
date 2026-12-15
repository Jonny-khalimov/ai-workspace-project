"""Feature 3 against the local Supabase stack: upload, the resumable job, RLS, retention, approval.

LLM_MODE=fake (a fixed meeting) and WAV instead of ffmpeg, so this runs without keys and programs.
Run with:  uv run pytest -m integration   (needs `supabase start`)
"""

import io
import json
import zipfile
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from app.config import get_settings
from app.main import app
from apps.meetings.worker import MeetingWorker, WorkerOptions
from core.llm.errors import AllModelsFailedError
from core.llm.gateway import LLMGateway, get_llm_gateway
from tests.audio.wav import WavFfmpeg, make_wav
from tests.conftest import FakeMailbox, SignedUpUser
from tests.test_documents_integration import SignUp, auth, team_of
from tests.test_feature2_integration import visible_as
from tests.test_worker_keys_integration import add_worker

pytestmark = pytest.mark.integration
settings = get_settings()
Db = psycopg.Connection[DictRow]
WAV = make_wav(57)


class Meetings:
    """The app with a fake gateway, and a worker that runs only when a test says so."""

    def __init__(self, client: TestClient, gateway: LLMGateway) -> None:
        self.client, self.gateway = client, gateway
        self.created: list[tuple[SignedUpUser, str]] = []
        self.worker = self.new_worker()

    def new_worker(self, **options: Any) -> MeetingWorker:
        """Also "after a restart": a new worker knows only what the database says."""
        self.worker = MeetingWorker(app.state.db_pool, self.gateway, WorkerOptions(ffmpeg=WavFfmpeg(), **options))
        return self.worker

    def run(self, meeting_id: str) -> bool:
        assert self.client.portal is not None
        return self.client.portal.call(self.worker.run_next, UUID(meeting_id))

    def create(self, user: SignedUpUser, team: UUID, **fields: Any) -> httpx.Response:
        body = {"title": "마케팅 회의", "meeting_date": "2026-12-10", "team_id": str(team), "consent": True,
                "audio_format": "wav", "audio_size": len(WAV), "participants": [{"name": "김민수"}], **fields}
        res = self.client.post("/meetings", headers=auth(user), json=body)
        if res.status_code == 201:
            self.created.append((user, res.json()["meeting"]["id"]))
        return res

    def upload(self, user: SignedUpUser, team: UUID, data: bytes = WAV, **fields: Any) -> str:
        created = self.create(user, team, **fields).json()
        put = httpx.put(created["upload"]["url"], content=data, headers={"Content-Type": created["upload"]["content_type"]})
        assert put.status_code == 200, put.text
        return str(created["meeting"]["id"])

    def process(self, user: SignedUpUser, team: UUID, **fields: Any) -> dict[str, Any]:
        meeting_id = self.upload(user, team, **fields)
        res = self.client.post(f"/meetings/{meeting_id}/uploaded", headers=auth(user))
        assert res.status_code == 202, res.text
        assert self.run(meeting_id)
        return self.get(user, meeting_id)

    def get(self, user: SignedUpUser, meeting_id: str) -> dict[str, Any]:
        res = self.client.get(f"/meetings/{meeting_id}", headers=auth(user))
        assert res.status_code == 200, res.text
        return dict(res.json())


@pytest.fixture
def meetings(monkeypatch: pytest.MonkeyPatch) -> Iterator[Meetings]:
    monkeypatch.setattr(MeetingWorker, "start", lambda self: None)  # no background loop in these tests
    gateway = LLMGateway.from_settings(settings.model_copy(update={"llm_mode": "fake"}))
    app.dependency_overrides[get_llm_gateway] = lambda: gateway
    try:
        with TestClient(app) as client:
            fixture = Meetings(client, gateway)
            yield fixture
            for user, meeting_id in fixture.created:
                client.delete(f"/meetings/{meeting_id}", headers=auth(user))
    finally:
        app.dependency_overrides.clear()


def code(res: httpx.Response) -> str:
    return str(res.json()["detail"]["code"])


def stored(admin_db: Db, meeting_id: str) -> int:
    row = admin_db.execute(
        "select count(*) as n from storage.objects where bucket_id = 'meetings' and name like %s", (f"%{meeting_id}%",)
    ).fetchone()
    assert row is not None
    return int(row["n"])


def execute_as(admin_db: Db, user: SignedUpUser, sql: str, *params: object) -> int:
    """Run a statement with the user's RLS identity; the number of changed rows."""
    with admin_db.transaction():
        admin_db.execute("select set_config('request.jwt.claims', %s, true)", (json.dumps(user.claims),))
        admin_db.execute("set local role authenticated")
        count = admin_db.execute(sql, params).rowcount
        admin_db.execute("reset role")
    return count


# ---- from the recording to the minutes -----------------------------------------------------------


def test_recording_to_minutes_and_chat(meetings: Meetings, sign_up: SignUp, admin_db: Db) -> None:
    user = sign_up("Meeting Co")
    team = team_of(admin_db, user)
    admin_db.execute("update public.profiles set full_name = '김민수' where id = %s", (user.user_id,))
    participant = {"member_id": str(user.user_id), "name": "김민수"}
    meeting = meetings.process(user, team, participants=[participant, {"name": "외부 손님"}])

    assert meeting["status"] == "ready" and meeting["processing_stage"] is None
    assert meeting["duration_s"] == pytest.approx(57, abs=0.1)
    assert len(meeting["segments"]) == 8 and meeting["speaker_source"] == "audio"
    assert {s["speaker_label"] for s in meeting["segments"]} == {"화자 1", "화자 2"}
    assert meeting["minutes"]["by_ai"] and meeting["minutes"]["data"]["attendees"] == ["김민수", "외부 손님"]
    assert meeting["consent_confirmed_by_name"] == "김민수"
    first = meeting["action_items"][0]
    assert (first["owner_member_id"], first["due_date"], first["segment_refs"]) == (str(user.user_id), "2026-12-18", [5])

    # The creator is told, and the temporary pieces are gone.
    events = meetings.client.get("/activity", headers=auth(user), params={"type": "meeting_processed"}).json()["items"]
    assert [(e["meeting_id"], e["meeting_title"], e["unread"]) for e in events] == [(meeting["id"], "마케팅 회의", True)]
    assert admin_db.execute("select 1 from public.meeting_audio_chunks where meeting_id = %s", (meeting["id"],)).fetchone() is None

    # Not in the document list, but chat finds it and cites the moment.
    assert meetings.client.get("/documents", headers=auth(user)).json()["total"] == 0
    res = meetings.client.post("/chat", headers=auth(user), json={
        "message": "광고 예산은 얼마로 결정했나요?", "document_ids": [meeting["document_id"]]})
    citations = [json.loads(line[6:]) for block in res.text.split("\n\n") if "event: citations" in block
                 for line in block.splitlines() if line.startswith("data: ")]
    cited = citations[-1]["citations"]
    assert cited, res.text
    assert cited[0]["meeting"]["meeting_id"] == meeting["id"] and cited[0]["meeting"]["meeting_date"] == "2026-12-10"
    assert any(c["meeting"]["start_s"] is not None for c in cited)

    docx = meetings.client.get(f"/meetings/{meeting['id']}/docx", headers=auth(user))
    assert "word/document.xml" in zipfile.ZipFile(io.BytesIO(docx.content)).namelist()
    assert httpx.get(meetings.client.get(f"/meetings/{meeting['id']}/audio-url", headers=auth(user)).json()["url"]).content == WAV


def test_a_failed_piece_does_not_lose_the_finished_ones(
    meetings: Meetings, sign_up: SignUp, admin_db: Db, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = sign_up("Resume Co")
    meeting_id = meetings.upload(user, team_of(admin_db, user))
    assert meetings.client.post(f"/meetings/{meeting_id}/uploaded", headers=auth(user)).status_code == 202
    meetings.new_worker(chunk_s=15.0)  # 57 s -> 4 pieces
    real, calls = meetings.gateway.transcribe, []

    async def transcribe(audio: Any, **kwargs: Any) -> Any:
        calls.append(audio.duration_s)
        if len(calls) == 3:
            limit = AllModelsFailedError("stt", ["limit"])
            limit.retry_after_s = 1200
            raise limit
        return await real(audio, **kwargs)

    monkeypatch.setattr(meetings.gateway, "transcribe", transcribe)
    assert meetings.run(meeting_id)
    waiting = meetings.get(user, meeting_id)
    # A free-tier limit: still "processing", with the time when it goes on. Two pieces are safe.
    assert (waiting["status"], waiting["chunks_done"], waiting["chunks_total"]) == ("processing", 2, 4)
    assert waiting["waiting_until"] is not None
    assert not meetings.run(meeting_id)  # not due yet

    admin_db.execute("update public.meeting_jobs set run_after = now() where meeting_id = %s", (meeting_id,))
    meetings.new_worker(chunk_s=15.0)  # the server was restarted
    assert meetings.run(meeting_id)
    assert meetings.get(user, meeting_id)["status"] == "ready"
    assert len(calls) == 5  # 2 done + 1 refused + the 2 that were missing


def test_a_crashed_worker_is_replaced_and_errors_end_as_failed(
    meetings: Meetings, sign_up: SignUp, admin_db: Db, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = sign_up("Crash Co")
    meeting_id = meetings.upload(user, team_of(admin_db, user))
    meetings.client.post(f"/meetings/{meeting_id}/uploaded", headers=auth(user))
    admin_db.execute("update public.meeting_jobs set claimed_at = now() where meeting_id = %s", (meeting_id,))
    assert not meetings.run(meeting_id)  # another worker has it
    admin_db.execute("update public.meeting_jobs set claimed_at = now() - interval '10 minutes' where meeting_id = %s",
                     (meeting_id,))

    async def broken(*_: Any, **__: Any) -> Any:
        raise AllModelsFailedError("stt", ["down"])

    real = meetings.gateway.transcribe
    monkeypatch.setattr(meetings.gateway, "transcribe", broken)
    for _ in range(3):  # its heartbeat stopped, so the job is taken over; three failures in a row end it
        assert meetings.run(meeting_id)
        admin_db.execute("update public.meeting_jobs set run_after = now() where meeting_id = %s and run_after < 'infinity'",
                         (meeting_id,))
    failed = meetings.get(user, meeting_id)
    assert (failed["status"], failed["error_code"]) == ("failed", "stt_failed")
    event = meetings.client.get("/activity", headers=auth(user), params={"type": "meeting_failed"}).json()["items"][0]
    assert event["failed"] and event["reason"] == "stt_failed"

    monkeypatch.setattr(meetings.gateway, "transcribe", real)
    assert meetings.client.post(f"/meetings/{meeting_id}/retry", headers=auth(user)).status_code == 202
    assert meetings.run(meeting_id)
    assert meetings.get(user, meeting_id)["status"] == "ready"


# ---- upload -----------------------------------------------------------------------------------------


def test_upload_rules(meetings: Meetings, sign_up: SignUp, admin_db: Db) -> None:
    user, stranger = sign_up("Upload Co"), sign_up("Stranger Co")
    team = team_of(admin_db, user)
    assert code(meetings.create(user, team, consent=False)) == "consent_required"
    too_big = meetings.create(user, team, audio_size=51 * 1024 * 1024)
    assert too_big.status_code == 413 and code(too_big) == "audio_too_big"
    assert code(meetings.create(stranger, team)) == "not_team_member"
    assert code(meetings.create(user, team, participants=[{"member_id": str(stranger.user_id), "name": "x"}])) == "unknown_member"

    # The signed URL works for its own path only.
    created = meetings.create(user, team).json()
    url = created["upload"]["url"]
    other_path = url.replace(created["meeting"]["id"], str(stranger.user_id))
    headers = {"Content-Type": "audio/wav"}
    assert httpx.put(other_path, content=WAV, headers=headers).status_code >= 400
    assert code(meetings.client.post(f"/meetings/{created['meeting']['id']}/uploaded", headers=auth(user))) == "upload_missing"
    assert httpx.put(url, content=WAV, headers=headers).status_code == 200
    assert httpx.put(url, content=WAV, headers=headers).status_code >= 400  # and for one upload only

    # Without a meeting row that names the path, Storage refuses, also with a valid login.
    path = f"{settings.supabase_url}/storage/v1/object/meetings/any/path/audio.wav"
    direct = httpx.post(path, content=WAV, headers={**headers, **auth(user), "apikey": settings.supabase_publishable_key})
    assert direct.status_code >= 400

    # The content is checked, not the name. The wrong file and its meeting are removed.
    fake = meetings.upload(user, team, data=b"%PDF-1.7 not audio" * 50)
    res = meetings.client.post(f"/meetings/{fake}/uploaded", headers=auth(user))
    assert res.status_code == 415 and code(res) == "audio_wrong_type"
    assert meetings.client.get(f"/meetings/{fake}", headers=auth(user)).status_code == 404 and stored(admin_db, fake) == 0


# ---- who can see what --------------------------------------------------------------------------------


def test_other_teams_and_organizations_see_nothing(meetings: Meetings, sign_up: SignUp, admin_db: Db) -> None:
    admin, stranger = sign_up("Secret Co"), sign_up("Outside Co")
    client = meetings.client
    general = team_of(admin_db, admin)
    sales = UUID(client.post("/teams", headers=auth(admin), json={"name": "Sales"}).json()["id"])
    member, colleague = add_worker(client, sign_up, admin, [sales]), add_worker(client, sign_up, admin, [general])
    team_meeting = meetings.process(member, sales)
    private = meetings.process(member, sales, private=True)

    tables = ("transcript_segments", "meeting_minutes", "action_items", "documents")
    for meeting, others in ((team_meeting, [colleague, stranger]), (private, [admin, colleague, stranger])):
        for other in others:
            for path in ("", "/audio-url", "/docx", "/minutes/1"):
                assert client.get(f"/meetings/{meeting['id']}{path}", headers=auth(other)).status_code == 404
            assert client.delete(f"/meetings/{meeting['id']}", headers=auth(other)).status_code == 404
            assert meeting["id"] not in [m["id"] for m in client.get("/meetings", headers=auth(other)).json()]
            assert visible_as(admin_db, other, "select count(*) n from public.meetings where id = %s", meeting["id"]) == 0
            for table in tables:
                assert visible_as(admin_db, other, f"select count(*) n from public.{table} where meeting_id = %s", meeting["id"]) == 0
            assert visible_as(admin_db, other, "select count(*) n from storage.objects where bucket_id = 'meetings' "
                              "and name like %s", f"%{meeting['id']}%") == 0
            assert visible_as(admin_db, other, "select count(*) n from public.activity_events where meeting_id = %s", meeting["id"]) == 0
    assert visible_as(admin_db, member, "select count(*) n from public.transcript_segments where meeting_id = %s", private["id"]) == 8

    # Not even its creator can rewrite the consent, the retention date or the path.
    for column, value in (("consent_confirmed_at", "2020-01-01"), ("audio_delete_after", "2099-01-01"), ("audio_path", "x")):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            execute_as(admin_db, member, f"update public.meetings set {column} = %s where id = %s", value, team_meeting["id"])
    with pytest.raises(psycopg.errors.InsufficientPrivilege):  # the job table has the signed link
        visible_as(admin_db, member, "select count(*) n from public.meeting_jobs")

    # A colleague of the same team may read and edit, but not delete; an admin of the team may.
    admin_db.execute("insert into public.team_members (team_id, user_id) values (%s, %s) on conflict do nothing", (sales, colleague.user_id))
    assert client.get(f"/meetings/{team_meeting['id']}", headers=auth(colleague)).json()["can_delete"] is False
    assert client.delete(f"/meetings/{team_meeting['id']}", headers=auth(colleague)).status_code == 403
    assert execute_as(admin_db, colleague, "delete from public.meetings where id = %s", team_meeting["id"]) == 0
    assert code(client.delete(f"/teams/{sales}", headers=auth(admin))) == "team_has_meetings"
    admin_db.execute("insert into public.team_members (team_id, user_id) values (%s, %s) on conflict do nothing", (sales, admin.user_id))
    assert client.delete(f"/meetings/{team_meeting['id']}", headers=auth(admin)).status_code == 204
    assert stored(admin_db, team_meeting["id"]) == 0
    row = admin_db.execute("select count(*) as n from public.documents where id = %s", (team_meeting["document_id"],)).fetchone()
    assert row is not None and row["n"] == 0  # the search index goes with it


# ---- retention and privacy ----------------------------------------------------------------------------


def test_retention_deletes_audio_and_keeps_the_rest(meetings: Meetings, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Retention Co")
    team = team_of(admin_db, admin)
    member = add_worker(meetings.client, sign_up, admin, [team])
    old, fresh = meetings.process(member, team, private=True), meetings.process(member, team)
    days = admin_db.execute("select extract(day from audio_delete_after - now()) + 1 as d from public.meetings where id = %s",
                            (old["id"],)).fetchone()
    assert days is not None and int(days["d"]) == settings.meeting_audio_retention_days
    admin_db.execute("update public.meetings set audio_delete_after = now() - interval '1 minute' where id = %s", (old["id"],))

    # At the exact time nobody can read it any more, although the file still exists.
    assert stored(admin_db, old["id"]) == 1
    assert meetings.client.get(f"/meetings/{old['id']}/audio-url", headers=auth(member)).status_code == 410

    # The admin can't see this private meeting, but their retention run removes its recording.
    res = meetings.client.post("/admin/retention/run", headers=auth(admin))
    assert res.status_code == 200 and res.json()["deleted_recordings"] == 1
    assert stored(admin_db, old["id"]) == 0 and stored(admin_db, fresh["id"]) == 1
    after = meetings.get(member, old["id"])
    assert after["audio_available"] is False and len(after["segments"]) == 8 and after["minutes"] is not None

    # Opening the list is enough for the creator's own recordings.
    admin_db.execute("update public.meetings set audio_delete_after = now() where id = %s", (fresh["id"],))
    assert meetings.client.get("/meetings", headers=auth(member)).status_code == 200
    assert stored(admin_db, fresh["id"]) == 0


def test_deleting_my_account_removes_my_private_recording(meetings: Meetings, sign_up: SignUp, admin_db: Db) -> None:
    admin = sign_up("Leaving Co")
    team = team_of(admin_db, admin)
    member = add_worker(meetings.client, sign_up, admin, [team])
    private, shared = meetings.process(member, team, private=True), meetings.process(member, team)
    res = meetings.client.request("DELETE", "/me", headers=auth(member), json={"confirm": "삭제"})
    assert res.status_code == 204, res.text
    assert stored(admin_db, private["id"]) == 0 and stored(admin_db, shared["id"]) == 1
    assert meetings.get(admin, shared["id"])["created_by"] is None  # the team keeps its meeting
    meetings.created.append((admin, shared["id"]))


# ---- edits ----------------------------------------------------------------------------------------------


def test_speakers_minutes_and_actions(meetings: Meetings, sign_up: SignUp, admin_db: Db) -> None:
    user = sign_up("Edit Co")
    meeting = meetings.process(user, team_of(admin_db, user), participants=[])
    url, headers, client = f"/meetings/{meeting['id']}", auth(user), meetings.client
    assert meeting["minutes"]["data"]["attendees"] == ["화자 1", "화자 2"]

    # Link one speaker to a member: transcript, and the minutes as a new version.
    linked = client.post(f"{url}/speakers", headers=headers, json={"label": "화자 1", "member_id": str(user.user_id)})
    assert linked.status_code == 204, linked.text
    now = meetings.get(user, meeting["id"])
    assert {s["speaker_label"] for s in now["segments"]} == {user.full_name, "화자 2"}
    assert now["minutes"]["version"] == 2 and now["minutes"]["data"]["attendees"] == [user.full_name, "화자 2"]
    # Giving 화자 2 the same name merges them, and keeps the link.
    client.post(f"{url}/speakers", headers=headers, json={"label": "화자 2", "name": user.full_name})
    now = meetings.get(user, meeting["id"])
    assert {(s["speaker_label"], s["speaker_member_id"]) for s in now["segments"]} == {(user.full_name, str(user.user_id))}
    assert client.post(f"{url}/speakers", headers=headers, json={"label": "화자 9", "name": "x"}).status_code == 404

    version = now["minutes"]["version"]
    data = {**now["minutes"]["data"], "overview": "수정한 개요: 협력사 워크숍"}
    assert client.put(f"{url}/minutes", headers=headers, json={"base_version": version, "data": data}).json()["version"] == version + 1
    stale = client.put(f"{url}/minutes", headers=headers, json={"base_version": version, "data": data})
    assert stale.status_code == 409 and code(stale) == "minutes_changed"
    assert client.get(f"{url}/minutes/1", headers=headers).json()["data"] == meeting["minutes"]["data"]

    item = meeting["action_items"][0]["id"]
    done = client.patch(f"{url}/actions/{item}", headers=headers, json={"status": "done"}).json()
    assert done["status"] == "done" and done["task"] == meeting["action_items"][0]["task"]
    assert client.patch(f"{url}/actions/{item}", headers=headers, json={"due_date": None}).json()["due_date"] is None

    # An owner taken from a speaker label is a guess, also in what leaves the app, until a person confirms it.
    admin_db.execute("update public.action_items set owner_name = '화자 2', owner_member_id = null, owner_confirmed = false "
                     "where id = %s", (item,))
    assert client.patch(f"{url}/actions/{item}", headers=headers, json={"status": "open"}).json()["owner_confirmed"] is False
    text = client.get(f"/documents/{meeting['document_id']}/text", headers=headers).text
    assert "화자 2 (확인 필요)" in text
    confirmed = client.patch(f"{url}/actions/{item}", headers=headers, json={"owner_name": "화자 2", "owner_member_id": None})
    assert confirmed.json()["owner_confirmed"] is True
    assert "확인 필요" not in client.get(f"/documents/{meeting['document_id']}/text", headers=headers).text

    added = client.post(f"{url}/actions", headers=headers, json={"task": "장소 예약"}).json()
    assert added["owner_confirmed"] is True
    assert client.delete(f"{url}/actions/{added['id']}", headers=headers).status_code == 204

    # The same job indexes the edited text again.
    admin_db.execute("update public.meeting_jobs set run_after = now() where meeting_id = %s", (meeting["id"],))
    assert meetings.run(meeting["id"])
    found = admin_db.execute("select count(*) as n from public.chunks where document_id = %s and content like '%%협력사 워크숍%%'",
                             (meeting["document_id"],)).fetchone()
    assert found is not None and found["n"] == 1
    assert len(client.get("/activity", headers=headers, params={"type": "meeting_processed"}).json()["items"]) == 1


def test_translation_of_the_minutes(meetings: Meetings, sign_up: SignUp, admin_db: Db) -> None:
    user = sign_up("English Co")
    meeting = meetings.process(user, team_of(admin_db, user))
    url = f"/documents/{meeting['document_id']}/translations/en"
    assert meetings.client.post(url, headers=auth(user)).status_code == 202
    translation = meetings.client.get(url, headers=auth(user)).json()
    assert translation["status"] == "done", translation
    assert any(b["type"] == "table" for b in translation["blocks"])


# ---- email and calendar: the existing approval ------------------------------------------------------------


@pytest.mark.parametrize("kind", ["email", "calendar"])
def test_nothing_is_sent_before_the_approval(
    meetings: Meetings, sign_up: SignUp, admin_db: Db, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = sign_up("Mail Co")
    client, mailbox = meetings.client, FakeMailbox()
    monkeypatch.setattr(app.state, "email_sender", mailbox)
    team = team_of(admin_db, user)
    guests_only = meetings.process(user, team)
    meeting = meetings.process(user, team, participants=[{"member_id": str(user.user_id), "name": "나"}, {"name": "손님"}])

    if kind == "email":
        res = client.post(f"/meetings/{guests_only['id']}/email", headers=auth(user))
        assert res.status_code == 422 and code(res) == "no_recipients"
    res = client.post(f"/meetings/{meeting['id']}/{kind}", headers=auth(user))
    assert res.status_code == 200, res.text
    approval, payload = res.json()["approval"], res.json()["approval"]["payload"]
    assert mailbox.sent == []
    if kind == "email":
        assert payload["to"] == [user.email] and "액션 아이템" in payload["body"]
        outside = client.post(f"/agent/actions/{approval['action_id']}/approve", headers=auth(user),
                              json={"edited_payload": {**payload, "to": ["someone@elsewhere.example"]}})
        assert outside.status_code == 422 and mailbox.sent == []
    else:
        assert payload["start"] == "2026-12-14T15:00:00+09:00" and res.json()["note"] is None

    done = client.post(f"/agent/actions/{approval['action_id']}/approve", headers=auth(user), json={})
    assert done.status_code == 200 and "event: done" in done.text, done.text
    if kind == "email":
        assert [m.to for m in mailbox.sent] == [[user.email]]
    else:
        ics = client.get(f"/agent/actions/{approval['action_id']}/ics", headers=auth(user)).text
        assert "DTSTART;TZID=Asia/Seoul:20261214T150000" in ics and mailbox.sent == []
