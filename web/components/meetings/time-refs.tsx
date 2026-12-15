"use client";

import { useI18n } from "@/lib/i18n";
import { formatClock, type Segment } from "@/lib/meetings";

/** What a click on a source needs: the transcript lines and the player (null = the audio is deleted). */
export type Sources = { segments: Segment[]; seek: ((seconds: number) => void) | null };

/** Where in the recording a decision or task comes from: "0:12" chips that play from there. */
export function TimeRefs({ refs, sources }: { refs: number[]; sources: Sources }) {
  const { t } = useI18n();
  const times = refs.flatMap((ref) => sources.segments.find((s) => s.idx === ref)?.start_s ?? []);
  if (times.length === 0) return null;
  return (
    <span className="ml-1 inline-flex flex-wrap gap-1 align-middle">
      {times.slice(0, 3).map((seconds) => (
        <button
          key={seconds}
          type="button"
          disabled={!sources.seek}
          onClick={() => sources.seek?.(seconds)}
          aria-label={t("meetings.page.jump", { time: formatClock(seconds) })}
          className="rounded bg-primary/10 px-1.5 text-xs font-medium text-primary tabular-nums enabled:hover:bg-primary/20"
          data-testid="time-ref"
        >
          {formatClock(seconds)}
        </button>
      ))}
    </span>
  );
}
