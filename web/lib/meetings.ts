/**
 * Feature 3: typed calls to the FastAPI /meetings endpoints, plus the direct upload to Storage.
 *
 * The recording never passes through our API (Cloud Run refuses bodies above ~32 MB): the API
 * creates the meeting and a signed upload URL for exactly one path, the browser PUTs the file
 * there, and then tells the API that it has arrived.
 */

import { downloadFile, type Approval, type Recipient } from "@/lib/agent";
import { ApiError, api, errorMessage, query } from "@/lib/api";
import type { Locale, Params, Translate } from "@/lib/i18n";

export const AUDIO_FORMATS = ["m4a", "mp3", "wav", "webm", "ogg"] as const;
export type AudioFormat = (typeof AUDIO_FORMATS)[number];

export type MeetingStatus = "uploading" | "processing" | "ready" | "failed";
export type MeetingStage = "queued" | "converting" | "transcribing" | "diarizing" | "writing_minutes" | "indexing";

/** member_id null = somebody from outside the organization (only a name). */
export type Participant = { member_id: string | null; name: string };

export type Meeting = {
  id: string;
  team_id: string;
  private: boolean;
  title: string;
  meeting_date: string; // "2026-12-10": a day in Korea, no time zone math
  participants: Participant[];
  duration_s: number | null;
  status: MeetingStatus;
  processing_stage: MeetingStage | null;
  chunks_total: number;
  chunks_done: number;
  waiting_until: string | null; // paused by a free-tier limit until then
  error_code: string | null;
  created_by: string | null;
  created_by_name: string | null;
  can_delete: boolean;
  created_at: string;
};

export type Segment = {
  idx: number;
  start_s: number;
  end_s: number;
  speaker_label: string;
  speaker_member_id: string | null;
  text: string;
};

/** `refs` are transcript line numbers (Segment.idx): where in the recording this was said. */
export type MinutesData = {
  overview: string;
  attendees: string[];
  agenda: string[];
  discussion: { topic: string; points: string[]; refs: number[] }[];
  decisions: { text: string; refs: number[] }[];
  next_meeting: { text: string; date: string | null; time: string | null; refs: number[] } | null;
};

export type MinutesVersion = { version: number; created_at: string; created_by_name: string | null; by_ai: boolean };
export type Minutes = MinutesVersion & { language: "ko" | "en"; data: MinutesData };

export type ActionItem = {
  id: string;
  owner_member_id: string | null;
  owner_name: string | null;
  owner_confirmed: boolean; // false: taken from a speaker label, which may be wrong
  task: string;
  due_date: string | null;
  status: "open" | "done";
  segment_refs: number[];
};
export type ActionFields = Pick<ActionItem, "owner_member_id" | "owner_name" | "task" | "due_date">;

export type MeetingDetail = Meeting & {
  consent_confirmed_by_name: string | null;
  consent_confirmed_at: string;
  audio_available: boolean;
  audio_delete_after: string;
  speaker_source: "audio" | "text" | "none" | null;
  document_id: string | null; // the search-index entry: chat and translation use it
  segments: Segment[];
  minutes: Minutes | null;
  versions: MinutesVersion[];
  action_items: ActionItem[];
};

export type MeetingSettings = { max_upload_mb: number; max_minutes: number; retention_days: number; formats: AudioFormat[] };

export type NewMeeting = {
  title: string;
  meeting_date: string;
  team_id: string;
  private: boolean;
  participants: Participant[];
  consent: boolean;
};

export const isBusy = (m: Meeting) => m.status === "processing";

export const getMeetingSettings = () => api<MeetingSettings>("/meetings/config");
export const listMeetings = (teamId: string | null) => api<Meeting[]>(`/meetings${query({ team_id: teamId })}`);
export const getMeeting = (id: string) => api<MeetingDetail>(`/meetings/${id}`);
export const retryMeeting = (id: string) => api<Meeting>(`/meetings/${id}/retry`, { method: "POST" });
export const deleteMeeting = (id: string) => api<void>(`/meetings/${id}`, { method: "DELETE" });
export const getAudioUrl = (id: string) => api<{ url: string; expires_in: number }>(`/meetings/${id}/audio-url`).then((r) => r.url);
export const downloadMinutes = (id: string) => downloadFile(`/meetings/${id}/docx`, "minutes.docx");

/** Rename a speaker or link them to a member. Giving them another speaker's name merges the two. */
export const changeSpeaker = (id: string, label: string, person: Participant) =>
  api<void>(`/meetings/${id}/speakers`, { method: "POST", json: { label, ...person } });

export const getMinutesVersion = (id: string, version: number) => api<Minutes>(`/meetings/${id}/minutes/${version}`);
export const saveMinutes = (id: string, baseVersion: number, data: MinutesData) =>
  api<Minutes>(`/meetings/${id}/minutes`, { method: "PUT", json: { base_version: baseVersion, data } });

export const addAction = (id: string, fields: ActionFields) =>
  api<ActionItem>(`/meetings/${id}/actions`, { method: "POST", json: fields });
export const updateAction = (id: string, actionId: string, changes: Partial<ActionFields & Pick<ActionItem, "status">>) =>
  api<ActionItem>(`/meetings/${id}/actions/${actionId}`, { method: "PATCH", json: changes });
export const deleteAction = (id: string, actionId: string) =>
  api<void>(`/meetings/${id}/actions/${actionId}`, { method: "DELETE" });

/** Prepares an email / calendar event for the approval card. Nothing is sent before it is approved. */
export type PreparedAction = { approval: Approval; note: "recipients_cut" | "date_guessed" | null };
export const prepareAction = (id: string, kind: "email" | "calendar") =>
  api<PreparedAction>(`/meetings/${id}/${kind}`, { method: "POST" });

// --- creating and uploading --------------------------------------------------------------------

/** Create the meeting, upload the recording directly to Storage, then start the processing. */
export async function createMeeting(
  meeting: NewMeeting,
  audio: { blob: Blob; format: AudioFormat },
  onProgress: (percent: number) => void,
): Promise<string> {
  const { meeting: created, upload } = await api<{ meeting: Meeting; upload: { url: string; content_type: string } }>("/meetings", {
    method: "POST",
    json: { ...meeting, audio_format: audio.format, audio_size: audio.blob.size },
  });
  try {
    await putFile(upload.url, audio.blob, upload.content_type, onProgress);
    await api<Meeting>(`/meetings/${created.id}/uploaded`, { method: "POST" });
  } catch (err) {
    // Leave no empty meeting behind. (The server may have removed it already: wrong file type.)
    await deleteMeeting(created.id).catch(() => undefined);
    throw err;
  }
  return created.id;
}

/** XMLHttpRequest, because fetch() can't report upload progress. */
function putFile(url: string, body: Blob, contentType: string, onProgress: (percent: number) => void): Promise<void> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", url);
    xhr.setRequestHeader("Content-Type", contentType);
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(Math.round((e.loaded / e.total) * 100));
    xhr.onload = () =>
      xhr.status < 300 ? resolve() : reject(new ApiError("Upload failed", xhr.status, xhr.status === 413 ? "audio_too_big" : "upload_failed"));
    xhr.onerror = () => reject(new ApiError("Upload failed", 0, "upload_failed"));
    xhr.send(body);
  });
}

const EXTENSIONS: Record<string, AudioFormat> = { m4a: "m4a", mp3: "mp3", wav: "wav", webm: "webm", ogg: "ogg", oga: "ogg", opus: "ogg" };

/** A first check by name, for a quick message. The server checks the real content after the upload. */
export function formatOfFile(name: string): AudioFormat | null {
  return EXTENSIONS[name.split(".").at(-1)?.toLowerCase() ?? ""] ?? null;
}

// --- people ------------------------------------------------------------------------------------

/** What the name field suggests: the name, with the address when two members share it. */
export function memberLabel(member: Recipient, all: Recipient[]): string {
  const name = member.full_name || member.email;
  return all.filter((m) => (m.full_name || m.email) === name).length > 1 ? `${name} (${member.email})` : name;
}

/** "김민수" -> that member; any other text -> a person from outside, kept as a name. */
export function toPerson(text: string, members: Recipient[]): Participant | null {
  const name = text.trim().replace(/\s+/g, " ");
  if (!name) return null;
  const member = members.find((m) => memberLabel(m, members) === name || m.email.toLowerCase() === name.toLowerCase());
  return member ? { member_id: member.user_id, name: member.full_name || member.email } : { member_id: null, name: name.slice(0, 60) };
}

/** Names typed before the member list had loaded are still plain names: link them now. */
export function linkMembers(participants: Participant[], members: Recipient[]): Participant[] {
  const linked = participants.map((p) => (p.member_id ? p : (toPerson(p.name, members) ?? p)));
  return linked.filter((p, i) => !p.member_id || linked.findIndex((x) => x.member_id === p.member_id) === i); // nobody twice
}

// --- dates and times ---------------------------------------------------------------------------

/** 754 -> "12:34", 4354 -> "1:12:34". */
export function formatClock(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const mmss = `${String(Math.floor(s / 60) % 60).padStart(s >= 3600 ? 2 : 1, "0")}:${String(s % 60).padStart(2, "0")}`;
  return s >= 3600 ? `${Math.floor(s / 3600)}:${mmss}` : mmss;
}

/** "2026-12-10" -> "2026년 12월 10일 (목)". UTC on both sides, so no time zone can shift the day. */
export function formatMeetingDate(day: string, locale: Locale): string {
  return new Intl.DateTimeFormat(locale === "ko" ? "ko-KR" : "en-US", {
    year: "numeric", month: "short", day: "numeric", weekday: "short", timeZone: "UTC",
  }).format(new Date(`${day}T00:00:00Z`));
}

/** Today in Korea as "2026-12-10" (the en-CA format), wherever the browser is. */
export const seoulToday = () => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Seoul" }).format(new Date());

/** The transcript line being spoken at `time`: the last one that has started (-1 = none yet). */
export function segmentAt(segments: Segment[], time: number): number {
  let low = 0;
  let high = segments.length;
  while (low < high) {
    const middle = (low + high) >> 1;
    if (segments[middle].start_s <= time) low = middle + 1;
    else high = middle;
  }
  return low - 1;
}

// --- citations ---------------------------------------------------------------------------------

/** A search result or citation that comes from a meeting: a moment instead of a page. */
export type MeetingRef = { meeting_id: string; meeting_date: string; start_s: number | null };

/** Opens the meeting; with a time, the audio plays from there. */
export function meetingHref(ref: MeetingRef): string {
  return `/workspace/meetings/${ref.meeting_id}${ref.start_s === null ? "" : `?t=${Math.floor(ref.start_s)}`}`;
}

/** "회의 12/10 · 12:34" */
export function meetingLabel(ref: MeetingRef, t: Translate): string {
  const [, month, day] = ref.meeting_date.split("-").map(Number);
  const label = t("meetings.citation", { date: `${month}/${day}` });
  return ref.start_s === null ? label : `${label} · ${formatClock(ref.start_s)}`;
}

// --- errors ------------------------------------------------------------------------------------

const ERROR_CODES = [
  "consent_required", "audio_too_big", "not_team_member", "unknown_member", "upload_missing", "upload_failed",
  "already_uploaded", "audio_wrong_type", "audio_missing", "storage_failed", "meeting_not_found", "meeting_not_ready",
  "not_failed", "not_allowed", "speaker_not_found", "name_required", "minutes_changed", "action_not_found", "no_recipients",
] as const;
type ErrorCode = (typeof ERROR_CODES)[number];

export function meetingError(err: unknown, t: Translate, params?: Params): string {
  const code = err instanceof ApiError ? err.code : undefined;
  if (ERROR_CODES.includes(code as ErrorCode)) return t(`meetings.errors.${code as ErrorCode}`, params);
  return errorMessage(err, t("common.unknownError"));
}

const FAILURES = [
  "audio_wrong_type", "audio_unreadable", "audio_empty", "audio_too_big", "audio_too_long", "audio_missing",
  "audio_download_failed", "audio_timeout", "ffmpeg_missing", "no_speech", "stt_failed", "ai_failed", "no_access",
] as const;
type Failure = (typeof FAILURES)[number];

/** Why the processing failed (meetings.error_code). */
export function failureReason(code: string | null, t: Translate): string {
  return t(`meetings.failures.${FAILURES.includes(code as Failure) ? (code as Failure) : "unexpected"}`);
}
