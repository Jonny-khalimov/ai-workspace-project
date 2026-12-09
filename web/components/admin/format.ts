import type { Locale } from "@/lib/i18n";

/**
 * Color follows the ENTITY, never its rank: each known model owns one palette slot, so a model
 * keeps its color when filters change which models appear. Unknown models share the last slot.
 */
const MODEL_SLOTS = [
  "gemini-3.8-flash",
  "openai/gpt-oss-120b",
  "gemini-3.5-flash-lite",
  "gemini-embedding-001",
  "qwen/qwen3.8-27b",
  "meta-llama/llama-prompt-guard-2-86m",
  "gemini-3.1-flash-lite",
];

export function modelSlot(model: string): number {
  const i = MODEL_SLOTS.indexOf(model);
  return i === -1 ? 8 : i + 1;
}

export const slotColor = (slot: number) => `var(--series-${slot})`;
export const modelColor = (model: string) => slotColor(modelSlot(model));

const intl = (locale: Locale) => (locale === "ko" ? "ko-KR" : "en-US");

export function fmtNumber(n: number | null | undefined, locale: Locale): string {
  return n === null || n === undefined ? "-" : new Intl.NumberFormat(intl(locale)).format(n);
}

export function fmtMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "-";
  return ms >= 1000 ? `${(ms / 1000).toFixed(ms >= 10_000 ? 0 : 1)}s` : `${Math.round(ms)}ms`;
}

export function fmtPct(rate: number | null | undefined, digits = 0): string {
  return rate === null || rate === undefined ? "-" : `${(rate * 100).toFixed(digits)}%`;
}

/** Costs here are fractions of a cent per call, so small values keep more decimals. */
export function fmtUsd(usd: number | null | undefined): string {
  if (usd === null || usd === undefined) return "-";
  if (usd === 0) return "$0";
  if (usd < 0.01) return `$${usd.toFixed(4)}`;
  return `$${usd.toFixed(2)}`;
}

/** "M/D" axis tick from "YYYY-MM-DD". */
export function shortDay(iso: string): string {
  const [, m, d] = iso.split("-");
  return `${Number(m)}/${Number(d)}`;
}

/** Today in Korean time as YYYY-MM-DD (the API counts days in KST). */
export function todayKst(): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Seoul" }).format(new Date());
}

export function addDays(iso: string, days: number): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}
