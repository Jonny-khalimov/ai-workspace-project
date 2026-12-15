"use client";

import { Mic, Pause, Play, RotateCcw, Square } from "lucide-react";
import { useEffect, useMemo } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { useI18n } from "@/lib/i18n";
import { formatClock } from "@/lib/meetings";
import { type Recording, useRecorder } from "@/lib/use-recorder";
import { cn } from "@/lib/utils";

type Props = {
  /** False until the consent box is ticked: nothing may be recorded before that. */
  allowed: boolean;
  maxMinutes: number;
  recording: Recording | null;
  onChange: (recording: Recording | null) => void;
  /** True while the microphone is in use, so the form can warn before leaving. */
  onActive: (active: boolean) => void;
  disabled?: boolean;
};

export function Recorder({ allowed, maxMinutes, recording, onChange, onActive, disabled }: Props) {
  const { t } = useI18n();
  const { state, seconds, start, pause, resume, stop } = useRecorder({
    maxSeconds: maxMinutes * 60,
    onDone: (result, hitLimit) => {
      onChange(result);
      if (hitLimit) toast.warning(t("meetings.recorder.stoppedAtLimit"));
    },
    onError: (error) => toast.error(t(`meetings.recorder.${error}`)),
  });
  useEffect(() => onActive(state !== "idle"), [state, onActive]);

  const url = useMemo(() => (recording ? URL.createObjectURL(recording.blob) : null), [recording]);
  useEffect(() => () => void (url && URL.revokeObjectURL(url)), [url]);

  if (state === "idle" && recording && url) {
    return (
      <div className="flex flex-col gap-3 rounded-xl border p-4" data-testid="recording-ready">
        <p className="text-sm font-medium">
          {t("meetings.recorder.ready")} · <span className="tabular-nums">{formatClock(recording.seconds)}</span>
        </p>
        <audio controls src={url} className="w-full" />
        <Button type="button" variant="outline" size="sm" className="w-fit" onClick={() => onChange(null)} disabled={disabled}>
          <RotateCcw />
          {t("meetings.recorder.again")}
        </Button>
      </div>
    );
  }

  if (state === "idle") {
    return (
      <div className="flex flex-col items-center gap-2 rounded-xl border-2 border-dashed px-6 py-8">
        <Button type="button" onClick={() => void start()} disabled={!allowed || disabled} data-testid="record-start">
          <Mic />
          {t("meetings.recorder.start")}
        </Button>
        {!allowed && <p className="text-sm text-muted-foreground">{t("meetings.form.consentFirst")}</p>}
      </div>
    );
  }

  const running = state === "recording";
  return (
    <div
      className={cn("flex flex-col items-center gap-4 rounded-xl border-2 px-6 py-8", running ? "border-red-500 bg-red-500/5" : "border-amber-500 bg-amber-500/5")}
      data-testid="recording-active"
      data-state={state}
    >
      <p className={cn("flex items-center gap-2 font-medium", running ? "text-red-600" : "text-amber-700 dark:text-amber-400")} role="status">
        <span className={cn("size-3 rounded-full", running ? "animate-pulse bg-red-600" : "bg-amber-500")} aria-hidden />
        {t(running ? "meetings.recorder.recording" : "meetings.recorder.paused")}
      </p>
      <p className="text-3xl font-semibold tabular-nums" role="timer">
        {formatClock(seconds)}
      </p>
      <div className="flex gap-2">
        <Button type="button" variant="outline" onClick={running ? pause : resume} data-testid="record-pause">
          {running ? <Pause /> : <Play />}
          {t(running ? "meetings.recorder.pause" : "meetings.recorder.resume")}
        </Button>
        <Button type="button" onClick={stop} data-testid="record-stop">
          <Square />
          {t("meetings.recorder.stop")}
        </Button>
      </div>
    </div>
  );
}
