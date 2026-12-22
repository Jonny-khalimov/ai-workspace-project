"use client";

import { Lock, Mic, Plus } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { ErrorState } from "@/components/error-state";
import { MeetingStatus } from "@/components/meetings/status";
import { PageHeader } from "@/components/shell/page-header";
import { RowsSkeleton } from "@/components/shell/skeletons";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { type Translate, useI18n } from "@/lib/i18n";
import { formatMeetingDate, isBusy, listMeetings, meetingError, type Meeting } from "@/lib/meetings";
import { useWorkspace } from "@/lib/workspace";

const POLL_MS = 3000;

export function durationLabel(seconds: number | null, t: Translate): string {
  if (seconds === null) return "-";
  return seconds < 60 ? t("meetings.secondsShort", { n: Math.round(seconds) }) : t("meetings.minutesShort", { n: Math.round(seconds / 60) });
}

/** /workspace/meetings: newest first, with live progress while a recording is processed. */
export function MeetingsView() {
  const { t, locale } = useI18n();
  const { teamId, withTeam } = useWorkspace();
  const [state, setState] = useState<{ teamId: string | null; meetings: Meeting[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let stale = false;
    listMeetings(teamId).then(
      (meetings) => {
        if (stale) return;
        setState({ teamId, meetings });
        setError(null);
      },
      (err: unknown) => !stale && setError(meetingError(err, t)),
    );
    return () => {
      stale = true;
    };
  }, [teamId, tick, t]);

  const meetings = state?.teamId === teamId ? state.meetings : null;
  const busy = meetings?.some(isBusy) ?? false;
  useEffect(() => {
    if (!busy) return;
    const timer = setInterval(() => setTick((n) => n + 1), POLL_MS);
    return () => clearInterval(timer);
  }, [busy]);

  return (
    <div className="mx-auto flex w-full max-w-6xl flex-col gap-5 p-4 sm:p-8">
      <PageHeader
        title={t("meetings.title")}
        subtitle={t("meetings.subtitle")}
        actions={
          // A full page load, not <Link>: only the recorder page's own HTML response allows the microphone.
          <Button onClick={() => window.location.assign(withTeam("/workspace/meetings/new"))} data-testid="new-meeting">
            <Plus />
            {t("meetings.new")}
          </Button>
        }
      />
      {error && <ErrorState message={error} onRetry={() => setTick((n) => n + 1)} />}
      {!meetings && !error && <RowsSkeleton rows={5} />}
      {meetings?.length === 0 && (
        <div className="m-auto flex max-w-sm flex-col items-center gap-3 rounded-xl border border-dashed p-8 text-center" data-testid="meetings-empty">
          <span className="flex size-12 items-center justify-center rounded-full bg-primary/10 text-primary">
            <Mic className="size-6" />
          </span>
          <p className="text-sm text-muted-foreground">{t("meetings.empty")}</p>
        </div>
      )}
      {meetings && meetings.length > 0 && (
        <div className="overflow-x-auto rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t("meetings.col.title")}</TableHead>
                <TableHead>{t("meetings.col.date")}</TableHead>
                <TableHead>{t("meetings.col.duration")}</TableHead>
                <TableHead>{t("meetings.col.status")}</TableHead>
                <TableHead>{t("meetings.col.participants")}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {meetings.map((m) => (
                <TableRow key={m.id} data-testid="meeting-row" data-status={m.status}>
                  <TableCell className="max-w-72">
                    <Link href={withTeam(`/workspace/meetings/${m.id}`)} className="flex items-center gap-2 font-medium hover:underline">
                      <span className="truncate">{m.title}</span>
                      {m.private && (
                        <Badge variant="secondary">
                          <Lock />
                          {t("meetings.privateBadge")}
                        </Badge>
                      )}
                    </Link>
                  </TableCell>
                  <TableCell className="whitespace-nowrap">{formatMeetingDate(m.meeting_date, locale)}</TableCell>
                  <TableCell className="whitespace-nowrap tabular-nums">{durationLabel(m.duration_s, t)}</TableCell>
                  <TableCell>
                    <MeetingStatus meeting={m} />
                  </TableCell>
                  <TableCell className="max-w-56 truncate text-muted-foreground" title={m.participants.map((p) => p.name).join(", ")}>
                    {m.participants.map((p) => p.name).join(", ") || "-"}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </div>
  );
}
