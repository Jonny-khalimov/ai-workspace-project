"use client";

import { ArrowLeft, FileAudio, Loader2, Mic, UploadCloud } from "lucide-react";
import Link from "next/link";
import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { loadRecipients, useRecipients } from "@/components/chat/approval-card";
import { ParticipantsField } from "@/components/meetings/participants-field";
import { Recorder } from "@/components/meetings/recorder";
import { PageHeader } from "@/components/shell/page-header";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Progress } from "@/components/ui/progress";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { formatSize } from "@/lib/documents";
import { useI18n } from "@/lib/i18n";
import {
  AUDIO_FORMATS,
  createMeeting,
  formatOfFile,
  getMeetingSettings,
  linkMembers,
  meetingError,
  type MeetingSettings,
  type Participant,
  seoulToday,
} from "@/lib/meetings";
import type { Recording } from "@/lib/use-recorder";
import { useWorkspace } from "@/lib/workspace";

// Until the API has answered. The server checks again with its own values.
const DEFAULTS: MeetingSettings = { max_upload_mb: 50, max_minutes: 120, retention_days: 30, formats: [...AUDIO_FORMATS] };
const MAX_PARTICIPANTS = 50;

/** /workspace/meetings/new: details, consent, then a file or a recording made right here. */
export function NewMeeting() {
  const { t } = useI18n();
  const { teams, teamId, withTeam } = useWorkspace();
  const [settings, setSettings] = useState(DEFAULTS);
  const [title, setTitle] = useState("");
  const [date, setDate] = useState(seoulToday);
  const [team, setTeam] = useState(teamId ?? teams[0]?.id ?? "");
  const [isPrivate, setPrivate] = useState(false);
  const [entered, setEntered] = useState<Participant[]>([]);
  const participants = linkMembers(entered, useRecipients()); // again when the member list arrives
  const [consent, setConsent] = useState(false);
  const [source, setSource] = useState<"upload" | "record">("upload");
  const [file, setFile] = useState<File | null>(null);
  const [recording, setRecording] = useState<Recording | null>(null);
  const [microphoneOn, setMicrophoneOn] = useState(false);
  const [progress, setProgress] = useState<number | null>(null); // null = not uploading
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    getMeetingSettings().then(setSettings, () => undefined);
  }, []);

  // A recording exists only in this tab: the browser asks before the tab is closed or reloaded.
  const unsaved = microphoneOn || recording !== null || progress !== null;
  const leaving = useRef(false);
  useEffect(() => {
    if (!unsaved) return;
    const warn = (e: BeforeUnloadEvent) => {
      if (!leaving.current) e.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [unsaved]);

  const formats = settings.formats.join(", ");
  const uploading = progress !== null;

  function checkSize(size: number): boolean {
    if (size <= settings.max_upload_mb * 1024 * 1024) return true;
    setError(t("meetings.errors.audio_too_big", { mb: settings.max_upload_mb }));
    return false;
  }

  function choose(next: File | undefined) {
    if (!next) return;
    setError(null);
    setFile(null);
    if (!formatOfFile(next.name)) setError(t("meetings.form.badFormat", { formats }));
    else if (checkSize(next.size)) setFile(next);
  }

  const fileFormat = file ? formatOfFile(file.name) : null;
  const audio = source === "record" ? recording : file && fileFormat ? { blob: file, format: fileFormat } : null;
  const ready = Boolean(title.trim() && date && team && consent && audio) && !microphoneOn && !uploading;

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!ready || !audio || !checkSize(audio.blob.size)) return;
    setError(null);
    setProgress(0);
    try {
      const people = linkMembers(participants, await loadRecipients()); // the list may still be loading
      const id = await createMeeting(
        { title, meeting_date: date, team_id: team, private: isPrivate, participants: people, consent },
        audio,
        setProgress,
      );
      toast.success(t("meetings.form.created"));
      // A full page load again: the next page's policy switches the microphone permission off.
      leaving.current = true;
      window.location.assign(withTeam(`/workspace/meetings/${id}`));
    } catch (err) {
      setError(meetingError(err, t, { mb: settings.max_upload_mb }));
      setProgress(null);
    }
  }

  const onActive = useCallback((active: boolean) => setMicrophoneOn(active), []);
  const teamNames = Object.fromEntries(teams.map((x) => [x.id, x.name]));

  return (
    <form onSubmit={(e) => void submit(e)} className="mx-auto flex w-full max-w-2xl flex-col gap-6 p-4 sm:p-8">
      <Link href={withTeam("/workspace/meetings")} className="flex w-fit items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
        <ArrowLeft className="size-4" />
        {t("meetings.title")}
      </Link>
      <PageHeader title={t("meetings.form.title")} />

      <div className="flex flex-col gap-2">
        <Label htmlFor="meeting-title">{t("meetings.form.name")}</Label>
        <Input
          id="meeting-title"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder={t("meetings.form.namePlaceholder")}
          maxLength={200}
          disabled={uploading}
          required
          data-testid="meeting-title"
        />
      </div>

      <div className="grid gap-4 sm:grid-cols-3">
        <div className="flex flex-col gap-2">
          <Label htmlFor="meeting-date">{t("meetings.form.date")}</Label>
          <Input id="meeting-date" type="date" value={date} onChange={(e) => setDate(e.target.value)} disabled={uploading} required data-testid="meeting-date" />
        </div>
        <div className="flex flex-col gap-2">
          <Label>{t("meetings.form.visibility")}</Label>
          <Select
            items={{ team: t("meetings.form.team"), private: t("meetings.form.private") }}
            value={isPrivate ? "private" : "team"}
            onValueChange={(v) => setPrivate(v === "private")}
            disabled={uploading}
          >
            <SelectTrigger className="w-full" aria-label={t("meetings.form.visibility")} data-testid="meeting-visibility">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="team">{t("meetings.form.team")}</SelectItem>
              <SelectItem value="private">{t("meetings.form.private")}</SelectItem>
            </SelectContent>
          </Select>
        </div>
        {!isPrivate && (
          <div className="flex flex-col gap-2">
            <Label>{t("common.team")}</Label>
            <Select items={teamNames} value={team} onValueChange={(v) => v && setTeam(v)} disabled={uploading}>
              <SelectTrigger className="w-full" aria-label={t("common.team")}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {teams.map((x) => (
                  <SelectItem key={x.id} value={x.id}>
                    {x.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        )}
      </div>
      {isPrivate && <p className="-mt-3 text-sm text-muted-foreground">{t("meetings.form.privateHint")}</p>}

      <div className="flex flex-col gap-2">
        <Label htmlFor="meeting-participants">{t("meetings.participants")}</Label>
        <ParticipantsField
          id="meeting-participants"
          value={participants}
          onChange={(next) => setEntered(next.slice(0, MAX_PARTICIPANTS))}
          disabled={uploading}
        />
      </div>

      <div className="flex flex-col gap-1.5 rounded-lg border bg-muted/40 p-4">
        <Label className="items-start leading-snug">
          <Checkbox checked={consent} onCheckedChange={setConsent} disabled={uploading || microphoneOn} data-testid="meeting-consent" />
          {t("meetings.form.consent")}
        </Label>
        <p className="pl-6 text-xs text-muted-foreground">{t("meetings.form.consentHint", { days: settings.retention_days })}</p>
      </div>

      <Tabs value={source} onValueChange={(v) => setSource(v as "upload" | "record")}>
        <TabsList>
          <TabsTrigger value="upload" disabled={microphoneOn || uploading}>
            <UploadCloud />
            {t("meetings.form.upload")}
          </TabsTrigger>
          <TabsTrigger value="record" disabled={uploading} data-testid="source-record">
            <Mic />
            {t("meetings.form.record")}
          </TabsTrigger>
        </TabsList>
        <TabsContent value="upload" className="flex flex-col gap-2 pt-2">
          <input
            ref={inputRef}
            type="file"
            accept={Object.values(settings.formats).map((f) => `.${f}`).join(",")}
            className="hidden"
            onChange={(e) => {
              choose(e.target.files?.[0]);
              e.target.value = ""; // choosing the same file again must fire a change
            }}
            disabled={!consent || uploading}
            data-testid="meeting-file"
          />
          <button
            type="button"
            onClick={() => inputRef.current?.click()}
            disabled={!consent || uploading}
            className="flex flex-col items-center gap-2 rounded-xl border-2 border-dashed px-6 py-8 text-center text-sm hover:bg-muted/50 disabled:cursor-not-allowed disabled:opacity-60"
          >
            <FileAudio className="size-6 text-muted-foreground" />
            <span className="font-medium">{file ? `${file.name} · ${formatSize(file.size)}` : t("meetings.form.choose")}</span>
            <span className="text-xs text-muted-foreground">
              {consent
                ? t("meetings.form.limits", { formats, mb: settings.max_upload_mb, minutes: settings.max_minutes })
                : t("meetings.form.consentFirst")}
            </span>
          </button>
        </TabsContent>
        <TabsContent value="record" className="pt-2">
          <Recorder
            allowed={consent}
            maxMinutes={settings.max_minutes}
            recording={recording}
            onChange={setRecording}
            onActive={onActive}
            disabled={uploading}
          />
        </TabsContent>
      </Tabs>

      {error && (
        <p className="rounded-md bg-destructive/10 p-3 text-sm text-destructive" role="alert" data-testid="meeting-error">
          {error}
        </p>
      )}
      {progress !== null && (
        <div className="flex flex-col gap-1 text-sm" role="status">
          <span>{t("meetings.form.uploading", { percent: progress })}</span>
          <Progress value={progress} aria-label={t("meetings.form.uploading", { percent: progress })} />
          <span className="text-xs text-muted-foreground">{t("meetings.form.keepOpen")}</span>
        </div>
      )}
      <Button type="submit" size="lg" disabled={!ready} data-testid="meeting-submit">
        {uploading && <Loader2 className="animate-spin" />}
        {t("meetings.form.submit")}
      </Button>
    </form>
  );
}
