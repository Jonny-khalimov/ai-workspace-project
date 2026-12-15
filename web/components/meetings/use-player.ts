"use client";

import { type RefObject, useCallback, useEffect, useRef, useState } from "react";

import { getAudioUrl, meetingError } from "@/lib/meetings";
import { useI18n } from "@/lib/i18n";

export type Player = {
  audioRef: RefObject<HTMLAudioElement | null>;
  url: string | null;
  error: string | null;
  /** Position in seconds: the transcript highlights the line at this time. */
  time: number;
  playing: boolean;
  seek: (seconds: number) => void;
  /** Event handlers for the <audio> element. */
  handlers: Pick<React.ComponentProps<"audio">, "onLoadedMetadata" | "onDurationChange" | "onTimeUpdate" | "onPlay" | "onPause" | "onError">;
};

/** The meeting's recording: loads its signed URL and keeps the position for the transcript. */
export function usePlayer(meetingId: string, available: boolean, startAt: number | null): Player {
  const { t } = useI18n();
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [time, setTime] = useState(startAt ?? 0);
  const [playing, setPlaying] = useState(false);
  // Where to go as soon as the file can be positioned (it is not loaded yet, or it is being measured).
  const wanted = useRef<{ at: number; play: boolean } | null>(null);
  const measuring = useRef(false);
  const renewed = useRef(false);

  const loadedFor = useRef<string | null>(null);

  const load = useCallback(
    () =>
      getAudioUrl(meetingId).then(setUrl, (err: unknown) => {
        loadedFor.current = null;
        setError(meetingError(err, t));
      }),
    [meetingId, t],
  );
  // Once per meeting: Next.js keeps a page in memory and runs its effects again on the next visit. A new
  // link would reload the player, and a citation's position would be lost. onError renews an expired link.
  useEffect(() => {
    if (!available || loadedFor.current === meetingId) return;
    loadedFor.current = meetingId;
    void load();
  }, [available, meetingId, load]);

  const go = useCallback((at: number, play: boolean) => {
    const audio = audioRef.current;
    if (!audio || audio.readyState < HTMLMediaElement.HAVE_METADATA || measuring.current) {
      wanted.current = { at, play };
      return;
    }
    audio.currentTime = at;
    // The browser may refuse to start sound on a page the user has not clicked yet: then it waits there.
    if (play) void audio.play().catch(() => undefined);
  }, []);

  const seek = useCallback(
    (seconds: number) => {
      setTime(seconds);
      go(seconds, true);
    },
    [go],
  );

  // A citation link (?t=754): also when the page is already open and only ?t= changes.
  useEffect(() => {
    if (startAt !== null) go(startAt, true);
  }, [startAt, go]);

  function arrive() {
    const next = wanted.current ?? { at: 0, play: false };
    wanted.current = null;
    go(next.at, next.play);
  }

  return {
    audioRef, url, error, time, playing, seek,
    handlers: {
      onLoadedMetadata: (e) => {
        // Browser recordings (webm) carry no length: the browser says "Infinity" and the slider does
        // not work. Jumping far beyond the end once makes it read to the end and learn the length.
        if (e.currentTarget.duration === Infinity) {
          measuring.current = true;
          e.currentTarget.currentTime = 1e7;
        } else arrive();
      },
      onDurationChange: (e) => {
        if (measuring.current && e.currentTarget.duration !== Infinity) {
          measuring.current = false;
          arrive();
        }
      },
      onTimeUpdate: (e) => {
        if (!measuring.current && !wanted.current) setTime(e.currentTarget.currentTime);
      },
      onPlay: () => setPlaying(true),
      onPause: () => setPlaying(false),
      onError: () => {
        // The signed URL has expired (the page was open for a long time): get a new one, once.
        if (renewed.current) return setError(t("meetings.errors.storage_failed"));
        renewed.current = true;
        wanted.current ??= { at: time, play: playing };
        void load();
      },
    },
  };
}
