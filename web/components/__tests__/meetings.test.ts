import { describe, expect, it } from "vitest";

import { citationHref } from "@/components/chat/citation-chip";
import type { Recipient } from "@/lib/agent";
import type { Citation } from "@/lib/chat";
import { translate, type Translate } from "@/lib/i18n";
import { allKorean } from "@/lib/i18n/messages/ko";
import { registerMessages } from "@/lib/i18n/store";
import { formatClock, formatOfFile, linkMembers, meetingLabel, type Segment, segmentAt, toPerson } from "@/lib/meetings";

registerMessages("ko", allKorean);
const ko: Translate = (key, params) => translate("ko", key, params);

const member = (user_id: string, full_name: string, email: string): Recipient => ({ user_id, full_name, email, is_me: false });

describe("meetings", () => {
  it("formats positions in a recording", () => {
    expect([0, 59.9, 754, 4354].map(formatClock)).toEqual(["0:00", "0:59", "12:34", "1:12:34"]);
  });

  it("finds the line being spoken, also in the pauses between lines", () => {
    const segments = [0, 5.5, 11.5].map((start_s, idx) => ({ idx, start_s, end_s: start_s + 5 }) as Segment);
    expect([0, 5.2, 5.5, 99].map((time) => segmentAt(segments, time))).toEqual([0, 0, 1, 2]);
    expect(segmentAt(segments.slice(1), 1)).toBe(-1);
  });

  it("links names to members, and keeps everybody else as a name", () => {
    const members = [member("1", "김민수", "a@example.com"), member("2", "이서연", "b@example.com"), member("3", "이서연", "c@example.com")];
    expect(toPerson(" 김민수 ", members)).toEqual({ member_id: "1", name: "김민수" });
    expect(toPerson("박외부", members)).toEqual({ member_id: null, name: "박외부" });
    // Two members with the same name: the name alone must not pick one of them.
    expect(toPerson("이서연", members)).toEqual({ member_id: null, name: "이서연" });
    expect(toPerson("이서연 (c@example.com)", members)).toEqual({ member_id: "3", name: "이서연" });
    expect(toPerson("  ", members)).toBeNull();
  });

  it("links names that were typed before the member list had loaded", () => {
    const typed = ["김민수", "박외부", "a@example.com"].map((name) => toPerson(name, [])!);
    expect(typed.every((p) => p.member_id === null)).toBe(true);
    expect(linkMembers(typed, [])).toEqual(typed); // still loading
    const members = [member("1", "김민수", "a@example.com")];
    // The name and the email are the same person: one entry. The guest stays a guest.
    expect(linkMembers(typed, members)).toEqual([{ member_id: "1", name: "김민수" }, { member_id: null, name: "박외부" }]);
  });

  it("recognizes audio files by name", () => {
    expect(["회의.M4A", "a.opus", "b.aiff", "noname"].map(formatOfFile)).toEqual(["m4a", "ogg", null, null]);
  });

  it("cites a moment in a meeting and opens it there", () => {
    const meeting = { meeting_id: "m1", meeting_date: "2026-12-10", start_s: 754.4 };
    expect(meetingLabel(meeting, ko)).toBe("회의 12/10 · 12:34");
    expect(meetingLabel({ ...meeting, start_s: null }, ko)).toBe("회의 12/10");
    const citation = { chunk_id: "c", document_id: "d", page_start: null } as Citation;
    expect(citationHref({ ...citation, meeting })).toBe("/workspace/meetings/m1?t=754");
    expect(citationHref(citation)).toBe("/workspace/documents/d?chunk=c");
  });
});
