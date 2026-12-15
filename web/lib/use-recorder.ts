"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import type { AudioFormat } from "@/lib/meetings";

/** Chrome/Firefox/Edge record webm/opus; Safari has only MP4 (the same container as .m4a). */
const TYPES: [mime: string, format: AudioFormat][] = [
  ["audio/webm;codecs=opus", "webm"],
  ["audio/ogg;codecs=opus", "ogg"],
  ["audio/mp4", "m4a"],
];
/** Plenty for speech in opus: about 14 MB per hour, so a long meeting fits the 50 MB limit. */
const BITS_PER_SECOND = 32_000;

export type Recording = { blob: Blob; format: AudioFormat; seconds: number };
export type RecorderError = "denied" | "noMicrophone" | "unsupported" | "empty";
type RecorderState = "idle" | "recording" | "paused";

type Live = { recorder: MediaRecorder; stream: MediaStream };

/** Microphone recording with pause. `seconds` counts only the recorded time, not the pauses. */
export function useRecorder({ maxSeconds, onDone, onError }: {
  maxSeconds: number;
  onDone: (recording: Recording, hitLimit: boolean) => void;
  onError: (error: RecorderError) => void;
}) {
  const [state, setState] = useState<RecorderState>("idle");
  const [seconds, setSeconds] = useState(0);
  const live = useRef<Live | null>(null);
  // Recorded time = finished stretches + the running one (Date.now() keeps counting in background tabs).
  const recorded = useRef(0);
  const runningSince = useRef<number | null>(null);

  const elapsed = () => (recorded.current + (runningSince.current ? Date.now() - runningSince.current : 0)) / 1000;

  const release = useCallback(() => {
    live.current?.stream.getTracks().forEach((track) => track.stop()); // the browser's red dot goes out
    live.current = null;
  }, []);
  useEffect(() => release, [release]); // leaving the page switches the microphone off

  const stop = useCallback(() => {
    if (live.current && live.current.recorder.state !== "inactive") live.current.recorder.stop();
  }, []);

  useEffect(() => {
    if (state !== "recording") return;
    const timer = setInterval(() => {
      setSeconds(elapsed());
      if (elapsed() >= maxSeconds) stop();
    }, 250);
    return () => clearInterval(timer);
  }, [state, maxSeconds, stop]);

  async function start() {
    const type = typeof MediaRecorder === "undefined" ? undefined : TYPES.find(([mime]) => MediaRecorder.isTypeSupported(mime));
    if (!type || !navigator.mediaDevices) return onError("unsupported");
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      return onError(err instanceof DOMException && err.name === "NotFoundError" ? "noMicrophone" : "denied");
    }
    const [mimeType, format] = type;
    const recorder = new MediaRecorder(stream, { mimeType, audioBitsPerSecond: BITS_PER_SECOND });
    const parts: Blob[] = [];
    recorder.ondataavailable = (e) => e.data.size && parts.push(e.data);
    recorder.onstop = () => {
      const length = elapsed();
      runningSince.current = null;
      release();
      setState("idle");
      const blob = new Blob(parts, { type: mimeType.split(";")[0] });
      if (blob.size) onDone({ blob, format, seconds: length }, length >= maxSeconds);
      else onError("empty");
    };
    live.current = { recorder, stream };
    recorded.current = 0;
    runningSince.current = Date.now();
    recorder.start(1000); // hand over data every second, so a crash of the encoder loses little
    setSeconds(0);
    setState("recording");
  }

  function pause() {
    live.current?.recorder.pause();
    recorded.current = elapsed() * 1000;
    runningSince.current = null;
    setState("paused");
  }

  function resume() {
    live.current?.recorder.resume();
    runningSince.current = Date.now();
    setState("recording");
  }

  return { state, seconds, start, pause, resume, stop };
}
