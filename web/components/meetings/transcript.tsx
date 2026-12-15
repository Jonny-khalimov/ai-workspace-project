"use client";

import { memo, useEffect, useRef } from "react";

import { useI18n } from "@/lib/i18n";
import { formatClock, type Segment, segmentAt } from "@/lib/meetings";
import { cn } from "@/lib/utils";

const COLORS = [
  "text-blue-700 dark:text-blue-400",
  "text-emerald-700 dark:text-emerald-400",
  "text-violet-700 dark:text-violet-400",
  "text-orange-700 dark:text-orange-400",
  "text-pink-700 dark:text-pink-400",
  "text-cyan-700 dark:text-cyan-400",
];

/** The speakers in the order in which they first speak. */
export const speakersOf = (segments: Segment[]) => [...new Set(segments.map((s) => s.speaker_label))];
export const speakerColor = (speakers: string[], label: string) => COLORS[speakers.indexOf(label) % COLORS.length];

type Props = { segments: Segment[]; time: number; playing: boolean; canPlay: boolean; onSeek: (seconds: number) => void };

/** Click a line to hear it; the line being spoken is highlighted and kept in view. */
export function Transcript({ segments, time, playing, canPlay, onSeek }: Props) {
  const boxRef = useRef<HTMLDivElement>(null);
  const current = segmentAt(segments, time);
  const speakers = speakersOf(segments);

  // Scroll only this box, never the page, and only when the spoken line changes.
  useEffect(() => {
    const box = boxRef.current;
    const line = box?.querySelector<HTMLElement>(`[data-line="${current}"]`);
    if (!box || !line || (current === 0 && !playing)) return;
    const top = line.offsetTop - box.offsetTop;
    if (top < box.scrollTop || top + line.offsetHeight > box.scrollTop + box.clientHeight) {
      box.scrollTo({ top: top - box.clientHeight / 3, behavior: "smooth" });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [current]);

  return (
    <div ref={boxRef} className="max-h-[60vh] overflow-y-auto rounded-lg border" data-testid="transcript">
      {segments.map((s, i) => (
        <Line
          key={s.idx}
          index={i}
          segment={s}
          first={i === 0 || segments[i - 1].speaker_label !== s.speaker_label}
          color={speakerColor(speakers, s.speaker_label)}
          current={i === current}
          disabled={!canPlay}
          onSeek={onSeek}
        />
      ))}
    </div>
  );
}

type LineProps = {
  index: number;
  segment: Segment;
  first: boolean; // first line of this speaker's turn: show the name
  color: string;
  current: boolean;
  disabled: boolean;
  onSeek: (seconds: number) => void;
};

// memo: the position changes several times a second, but only two lines look different then.
const Line = memo(function Line({ index, segment: s, first, color, current, disabled, onSeek }: LineProps) {
  const { t } = useI18n();
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={() => onSeek(s.start_s)}
      aria-current={current || undefined}
      title={disabled ? undefined : t("meetings.page.jump", { time: formatClock(s.start_s) })}
      data-testid="transcript-line"
      data-line={index}
      data-current={current}
      className={cn(
        "flex w-full gap-3 px-3 py-1.5 text-left text-sm leading-relaxed enabled:hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring",
        first && index > 0 && "border-t",
        current && "bg-primary/10",
      )}
    >
      <span className="w-12 shrink-0 pt-px text-xs leading-relaxed text-muted-foreground tabular-nums">{formatClock(s.start_s)}</span>
      <span className="min-w-0 flex-1">
        {first && <span className={cn("block text-xs font-semibold", color)}>{s.speaker_label}</span>}
        <span lang="ko">{s.text}</span>
      </span>
    </button>
  );
});
