"use client";

import { Clock, Loader2, TriangleAlert } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Progress } from "@/components/ui/progress";
import { formatDateTime, useI18n } from "@/lib/i18n";
import { failureReason, isBusy, type Meeting, type MeetingStage } from "@/lib/meetings";

/** Where each stage starts on the bar. Transcribing takes longest and moves with every finished piece. */
const STAGE_START: Record<MeetingStage, number> = {
  queued: 0, converting: 5, transcribing: 10, diarizing: 70, writing_minutes: 80, indexing: 95,
};

function percentDone(m: Meeting): number {
  const stage = m.processing_stage ?? "queued";
  const done = stage === "transcribing" && m.chunks_total ? (m.chunks_done / m.chunks_total) * 60 : 0;
  return Math.round(STAGE_START[stage] + done);
}

/** Ready / failed badge, or the current stage with progress. */
export function MeetingStatus({ meeting }: { meeting: Meeting }) {
  const { t, locale } = useI18n();
  if (!isBusy(meeting)) {
    const failed = meeting.status === "failed";
    return (
      <Badge variant={failed ? "destructive" : "secondary"} title={failed ? failureReason(meeting.error_code, t) : undefined}>
        {failed && <TriangleAlert />}
        {t(`meetings.status.${meeting.status}`)}
      </Badge>
    );
  }
  const stage = meeting.processing_stage ?? "queued";
  const label = t(`meetings.stages.${stage}`);
  return (
    <div className="flex min-w-44 flex-col gap-1" role="status">
      <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
        {meeting.waiting_until ? <Clock className="size-3.5" /> : <Loader2 className="size-3.5 animate-spin" />}
        {label}
        {stage === "transcribing" && meeting.chunks_total > 1 && ` ${meeting.chunks_done}/${meeting.chunks_total}`}
      </span>
      <Progress value={percentDone(meeting)} aria-label={label} />
      {meeting.waiting_until && (
        <span className="text-xs text-amber-700 dark:text-amber-400">
          {t("meetings.waiting", { time: formatDateTime(meeting.waiting_until, locale) })}
        </span>
      )}
    </div>
  );
}
