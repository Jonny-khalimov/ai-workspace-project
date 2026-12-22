"use client";

import { ArrowLeft, CalendarPlus, Download, Loader2, Lock, Mail, MessageSquare, RotateCw, Trash2 } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import { toast } from "sonner";

import { ErrorState } from "@/components/error-state";
import { ActionItems } from "@/components/meetings/action-items";
import { MeetingTranslation } from "@/components/meetings/meeting-translation";
import { durationLabel } from "@/components/meetings/meetings-view";
import { MinutesView } from "@/components/meetings/minutes-view";
import { PreparedActionDialog } from "@/components/meetings/prepared-action";
import { Speakers } from "@/components/meetings/speakers";
import { MeetingStatus } from "@/components/meetings/status";
import { Transcript } from "@/components/meetings/transcript";
import { usePlayer } from "@/components/meetings/use-player";
import { PageSkeleton } from "@/components/shell/skeletons";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { formatDateTime, useI18n } from "@/lib/i18n";
import {
  deleteMeeting,
  downloadMinutes,
  failureReason,
  formatMeetingDate,
  getMeeting,
  isBusy,
  meetingError,
  type MeetingDetail,
  type PreparedAction,
  prepareAction,
  retryMeeting,
} from "@/lib/meetings";
import { useWorkspace } from "@/lib/workspace";

const POLL_MS = 2000;

/** /workspace/meetings/[id]. ?t=754 (from a citation) plays the recording from that second. */
export function MeetingDetailView() {
  const { t } = useI18n();
  const { withTeam } = useWorkspace();
  const { id } = useParams<{ id: string }>();
  const [meeting, setMeeting] = useState<MeetingDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(
    () =>
      getMeeting(id).then(
        (next) => {
          setMeeting(next);
          setError(null);
        },
        (err: unknown) => setError(meetingError(err, t)),
      ),
    [id, t],
  );
  useEffect(() => {
    void load();
  }, [load]);

  const busy = meeting !== null && isBusy(meeting);
  useEffect(() => {
    if (!busy) return;
    const timer = setInterval(() => void load(), POLL_MS);
    return () => clearInterval(timer);
  }, [busy, load]);

  if (!meeting && !error) return <PageSkeleton />;
  return (
    <div className="mx-auto flex w-full max-w-6xl flex-col gap-5 p-4 sm:p-8">
      <Link href={withTeam("/workspace/meetings")} className="flex w-fit items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
        <ArrowLeft className="size-4" />
        {t("meetings.title")}
      </Link>
      {error && (meeting ? <ErrorState compact message={error} onRetry={() => void load()} /> : <ErrorState message={error} onRetry={() => void load()} />)}
      {meeting && (
        <>
          <Header meeting={meeting} onChanged={load} />
          {meeting.status === "ready" ? <Content key={meeting.id} meeting={meeting} onChanged={load} /> : <NotReady meeting={meeting} onChanged={load} />}
        </>
      )}
    </div>
  );
}

type Props = { meeting: MeetingDetail; onChanged: () => Promise<void> };
type Task = "docx" | "email" | "calendar" | "delete";

function Header({ meeting, onChanged }: Props) {
  const { t, locale } = useI18n();
  const { withTeam } = useWorkspace();
  const router = useRouter();
  const [running, setRunning] = useState<Task | null>(null);
  const [prepared, setPrepared] = useState<PreparedAction | null>(null);
  const [confirming, setConfirming] = useState(false);
  const ready = meeting.status === "ready";

  async function run(task: Task, action: () => Promise<void>) {
    setRunning(task);
    try {
      await action();
    } catch (err) {
      toast.error(meetingError(err, t));
      void onChanged();
    } finally {
      setRunning(null);
    }
  }
  const prepare = (kind: "email" | "calendar") => run(kind, async () => setPrepared(await prepareAction(meeting.id, kind)));
  const remove = () =>
    run("delete", async () => {
      await deleteMeeting(meeting.id);
      toast.success(t("meetings.deleted"));
      router.replace(withTeam("/workspace/meetings"));
    });

  const buttons = [
    { task: "docx", icon: Download, label: t("meetings.page.download"), onClick: () => run("docx", () => downloadMinutes(meeting.id)) },
    { task: "email", icon: Mail, label: t("meetings.page.email"), onClick: () => prepare("email") },
    { task: "calendar", icon: CalendarPlus, label: t("meetings.page.calendar"), onClick: () => prepare("calendar") },
  ] as const;

  return (
    <header className="flex flex-col gap-3">
      <div className="flex flex-wrap items-start gap-3">
        <h1 className="min-w-0 flex-1 text-2xl font-semibold break-words" data-testid="meeting-heading">
          {meeting.title}
        </h1>
        {meeting.private && (
          <Badge variant="secondary">
            <Lock />
            {t("meetings.privateBadge")}
          </Badge>
        )}
        <div data-testid="meeting-status" data-status={meeting.status}>
          <MeetingStatus meeting={meeting} />
        </div>
      </div>
      <dl className="flex flex-wrap gap-x-6 gap-y-1 text-sm">
        {[
          [t("meetings.col.date"), formatMeetingDate(meeting.meeting_date, locale)],
          [t("meetings.col.duration"), durationLabel(meeting.duration_s, t)],
          [t("meetings.participants"), meeting.participants.map((p) => p.name).join(", ") || t("meetings.noParticipants")],
          [t("meetings.page.createdBy"), meeting.created_by_name ?? "-"],
        ].map(([label, value]) => (
          <div key={label} className="flex gap-2">
            <dt className="shrink-0 text-muted-foreground">{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      <div className="flex flex-wrap gap-2">
        {ready && meeting.document_id && (
          <Button size="sm" nativeButton={false} render={<Link href={withTeam(`/workspace/chat?doc=${meeting.document_id}`)} />} data-testid="meeting-ask">
            <MessageSquare />
            {t("meetings.page.ask")}
          </Button>
        )}
        {ready &&
          buttons.map(({ task, icon: Icon, label, onClick }) => (
            <Button key={task} size="sm" variant="outline" disabled={running !== null} onClick={() => void onClick()} data-testid={`meeting-${task}`}>
              {running === task ? <Loader2 className="animate-spin" /> : <Icon />}
              {label}
            </Button>
          ))}
        {meeting.can_delete && (
          <Button size="sm" variant="outline" className="text-destructive" onClick={() => setConfirming(true)} data-testid="meeting-delete">
            <Trash2 />
            {t("meetings.delete")}
          </Button>
        )}
      </div>

      {prepared && <PreparedActionDialog action={prepared} onClose={() => setPrepared(null)} />}
      <AlertDialog open={confirming} onOpenChange={(open) => !open && running !== "delete" && setConfirming(false)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("meetings.deleteTitle")}</AlertDialogTitle>
            <AlertDialogDescription>{t("meetings.deleteBody", { title: meeting.title })}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={running === "delete"}>{t("common.cancel")}</AlertDialogCancel>
            <Button variant="destructive" disabled={running === "delete"} onClick={() => void remove()} data-testid="meeting-delete-confirm">
              {running === "delete" && <Loader2 className="animate-spin" />}
              {t("common.delete")}
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </header>
  );
}

function NotReady({ meeting, onChanged }: Props) {
  const { t } = useI18n();
  const [retrying, setRetrying] = useState(false);

  async function retry() {
    setRetrying(true);
    try {
      await retryMeeting(meeting.id);
      await onChanged();
    } catch (err) {
      toast.error(meetingError(err, t));
    } finally {
      setRetrying(false);
    }
  }

  return (
    <div className="flex flex-col items-center gap-3 rounded-lg border p-6 text-center text-sm" data-testid="meeting-not-ready">
      {meeting.status === "failed" ? (
        <>
          <p className="text-destructive">{failureReason(meeting.error_code, t)}</p>
          <Button size="sm" variant="outline" onClick={() => void retry()} disabled={retrying} data-testid="meeting-retry">
            {retrying ? <Loader2 className="animate-spin" /> : <RotateCw />}
            {t("meetings.retry")}
          </Button>
        </>
      ) : (
        <p className="text-muted-foreground">{t(meeting.status === "uploading" ? "meetings.neverUploaded" : "meetings.processingHint")}</p>
      )}
    </div>
  );
}

function Content({ meeting, onChanged }: Props) {
  const { t, locale } = useI18n();
  const params = useSearchParams();
  const fromLink = params.get("t");
  const startAt = fromLink !== null && Number.isFinite(Number(fromLink)) ? Math.max(0, Number(fromLink)) : null;
  const { audioRef, url, error, time, playing, seek: jump, handlers } = usePlayer(meeting.id, meeting.audio_available, startAt);
  const seek = meeting.audio_available ? jump : null;
  const sources = useMemo(() => ({ segments: meeting.segments, seek }), [meeting.segments, seek]);
  const [tab, setTab] = useState("minutes");

  return (
    <div className="grid items-start gap-6 lg:grid-cols-2">
      <Tabs value={tab} onValueChange={(v) => setTab(v as string)} className="min-w-0 lg:order-1">
        <TabsList>
          <TabsTrigger value="minutes">{t("meetings.page.tabMinutes")}</TabsTrigger>
          {meeting.document_id && meeting.minutes?.language === "ko" && (
            <TabsTrigger value="english" data-testid="tab-english">
              {t("meetings.page.tabEnglish")}
            </TabsTrigger>
          )}
        </TabsList>
        <TabsContent value="minutes" className="pt-3">
          {meeting.minutes && (
            <MinutesView
              meetingId={meeting.id}
              minutes={meeting.minutes}
              versions={meeting.versions}
              sources={sources}
              actions={<ActionItems meetingId={meeting.id} items={meeting.action_items} sources={sources} onChanged={onChanged} />}
              onSaved={onChanged}
            />
          )}
        </TabsContent>
        <TabsContent value="english" className="pt-3">
          {tab === "english" && meeting.document_id && <MeetingTranslation documentId={meeting.document_id} />}
        </TabsContent>
      </Tabs>

      <div className="order-first flex min-w-0 flex-col gap-4 lg:sticky lg:top-4 lg:order-2">
        {meeting.audio_available ? (
          <div className="flex flex-col gap-1">
            {url && (
              <audio
                ref={audioRef}
                src={url}
                controls
                preload="metadata"
                className="w-full"
                aria-label={t("meetings.page.audio")}
                data-testid="meeting-audio"
                {...handlers}
              />
            )}
            {error && <p className="text-sm text-destructive">{error}</p>}
            <p className="text-xs text-muted-foreground">{t("meetings.page.audioUntil", { date: formatDateTime(meeting.audio_delete_after, locale) })}</p>
          </div>
        ) : (
          <p className="rounded-md bg-muted p-3 text-sm text-muted-foreground">{t("meetings.page.audioGone")}</p>
        )}
        <Speakers meeting={meeting} onChanged={onChanged} />
        <section className="flex flex-col gap-2">
          <h2 className="text-base font-semibold">{t("meetings.page.transcript")}</h2>
          <Transcript segments={meeting.segments} time={time} playing={playing} canPlay={meeting.audio_available} onSeek={jump} />
        </section>
        <p className="text-xs text-muted-foreground">
          {t("meetings.page.consent", {
            name: meeting.consent_confirmed_by_name ?? "-",
            date: formatDateTime(meeting.consent_confirmed_at, locale),
          })}
        </p>
      </div>
    </div>
  );
}
