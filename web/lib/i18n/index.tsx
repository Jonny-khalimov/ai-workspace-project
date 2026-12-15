"use client";

/**
 * Tiny i18n: two dictionaries (ko default, en), a typed t() and locale-aware dates.
 *
 *   const { t, locale, setLocale } = useI18n();
 *   t("chat.send")                      -> "보내기" / "Send"
 *   t("docs.list.total", { n: 12 })     -> "총 12개" / "12 total"
 *
 * Keys are checked by TypeScript (a typo is a compile error). The choice is saved in
 * localStorage. No library: we need ~300 strings and two languages, nothing more.
 */

import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useSyncExternalStore } from "react";

import { en } from "@/lib/i18n/en";
import { ko } from "@/lib/i18n/ko";

export type Locale = "ko" | "en";

/** ko's shape with every text widened to `string` (ko itself is `as const`). */
type Widen<T> = { [K in keyof T]: T[K] extends string ? string : Widen<T[K]> };
export type Dict = Widen<typeof ko>;

/** "chat.send" | "docs.list.total" | ... : every leaf path of the dictionary. */
type Leaves<T, P extends string = ""> = {
  [K in keyof T & string]: T[K] extends string ? `${P}${K}` : Leaves<T[K], `${P}${K}.`>;
}[keyof T & string];
export type MessageKey = Leaves<Dict>;
export type Params = Record<string, string | number>;
export type Translate = (key: MessageKey, params?: Params) => string;

const DICTS: Record<Locale, Dict> = { ko, en };
const STORAGE_KEY = "locale";

export function translate(locale: Locale, key: MessageKey, params?: Params): string {
  let node: unknown = DICTS[locale];
  for (const part of key.split(".")) node = (node as Record<string, unknown>)[part];
  const text = typeof node === "string" ? node : key;
  return params ? text.replace(/\{(\w+)\}/g, (m, name: string) => (name in params ? String(params[name]) : m)) : text;
}

// --- locale store (localStorage + an event so every component updates together) ---------

const listeners = new Set<() => void>();

/** The saved locale, readable outside React (e.g. to translate API errors). */
export function readLocale(): Locale {
  try {
    return localStorage.getItem(STORAGE_KEY) === "en" ? "en" : "ko";
  } catch {
    return "ko";
  }
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  window.addEventListener("storage", listener); // another tab changed it
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", listener);
  };
}

function writeLocale(locale: Locale) {
  try {
    localStorage.setItem(STORAGE_KEY, locale);
  } catch {
    // private mode: the choice just isn't remembered
  }
  listeners.forEach((l) => l());
}

// --- context -----------------------------------------------------------------------------

type I18n = {
  locale: Locale;
  setLocale: (locale: Locale) => void;
  t: Translate;
};

const I18nContext = createContext<I18n | null>(null);

export function I18nProvider({ children }: { children: ReactNode }) {
  // The server (and the first browser render) use Korean; then the saved choice applies.
  const locale = useSyncExternalStore(subscribe, readLocale, () => "ko" as Locale);

  useEffect(() => {
    document.documentElement.lang = locale;
  }, [locale]);

  const t = useCallback((key: MessageKey, params?: Params) => translate(locale, key, params), [locale]);
  const value = useMemo(() => ({ locale, setLocale: writeLocale, t }), [locale, t]);
  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18n {
  const value = useContext(I18nContext);
  if (!value) throw new Error("useI18n must be used inside <I18nProvider>");
  return value;
}

// --- dates -------------------------------------------------------------------------------

const intlLocale = (locale: Locale) => (locale === "ko" ? "ko-KR" : "en-US");

function startOfDay(d: Date): number {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
}

/** Whole calendar days between `date` and `now` (0 = today, 1 = yesterday). */
export function daysAgo(date: Date, now: Date = new Date()): number {
  return Math.round((startOfDay(now) - startOfDay(date)) / 86_400_000);
}

/** "오늘" / "어제" / "12월 7일" (this year) / "2025년 12월 7일". */
export function formatDay(iso: string, locale: Locale, now: Date = new Date()): string {
  const date = new Date(iso);
  const days = daysAgo(date, now);
  if (days === 0) return translate(locale, "dates.today");
  if (days === 1) return translate(locale, "dates.yesterday");
  const sameYear = date.getFullYear() === now.getFullYear();
  return new Intl.DateTimeFormat(intlLocale(locale), {
    month: "short",
    day: "numeric",
    ...(sameYear ? {} : { year: "numeric" }),
  }).format(date);
}

/** formatDay + the time: "오늘 14:05", "12월 7일 09:30". */
export function formatDateTime(iso: string, locale: Locale, now: Date = new Date()): string {
  const time = new Intl.DateTimeFormat(intlLocale(locale), { hour: "2-digit", minute: "2-digit" }).format(new Date(iso));
  return `${formatDay(iso, locale, now)} ${time}`;
}

export type DayGroup = "today" | "yesterday" | "last7" | "older";

export function dayGroup(iso: string, now: Date = new Date()): DayGroup {
  const days = daysAgo(new Date(iso), now);
  return days <= 0 ? "today" : days === 1 ? "yesterday" : days < 7 ? "last7" : "older";
}
