"use client";

/**
 * Tiny i18n: Korean (default) and English, a typed t() and locale-aware dates.
 *
 *   const { t, locale, setLocale } = useI18n();
 *   t("chat.send")                      -> "보내기" / "Send"
 *   t("docs.list.total", { n: 12 })     -> "총 12개" / "12 total"
 *
 * Keys are checked by TypeScript (a typo is a compile error). The choice is saved in localStorage.
 *
 * Loading (performance): the text is split into namespaces (see types.ts). A layout passes the
 * KOREAN parts its pages need as props, so they arrive with the HTML as data, not as JavaScript:
 *
 *   app/layout.tsx         <I18nProvider messages={{ core }}>
 *   app/lease/layout.tsx     <I18nProvider messages={{ lease }}>   (nested: adds to its parent)
 *
 * English is downloaded only when someone picks it, and only the parts that page uses.
 * Until it arrives the page simply stays Korean, so nothing ever shows a raw key.
 */

import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useSyncExternalStore } from "react";

import {
  isLoaded,
  loadedMessages,
  lookup,
  format,
  messagesVersion,
  registerMessages,
  subscribeMessages,
} from "@/lib/i18n/store";
import type { Bundle, Locale, MessageKey, Namespace, Params, Translate } from "@/lib/i18n/types";

export type { Dict, Locale, MessageKey, Params, Translate } from "@/lib/i18n/types";
export { translate } from "@/lib/i18n/store";

const STORAGE_KEY = "locale";

// --- English loaders: one small chunk per namespace, fetched on demand ---------------------

const ENGLISH: Record<Namespace, () => Promise<object>> = {
  core: () => import("@/lib/i18n/messages/en/core").then((m) => m.core),
  landing: () => import("@/lib/i18n/messages/en/landing").then((m) => m.landing),
  lease: () => import("@/lib/i18n/messages/en/lease").then((m) => m.lease),
  career: () => import("@/lib/i18n/messages/en/career").then((m) => m.career),
  workspace: () => import("@/lib/i18n/messages/en/workspace").then((m) => m.workspace),
};
const pending = new Map<Namespace, Promise<void>>();

function loadEnglish(namespaces: Namespace[]): Promise<void> {
  return Promise.all(
    namespaces.map((ns) => {
      if (isLoaded("en", ns)) return undefined;
      let promise = pending.get(ns);
      if (!promise) {
        promise = ENGLISH[ns]()
          .then((messages) => registerMessages("en", { [ns]: messages } as Bundle))
          .catch(() => void pending.delete(ns)); // offline: try again next time
        pending.set(ns, promise);
      }
      return promise;
    }),
  ).then(() => undefined);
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
  /** Saves the choice; resolves once that language's text for this page is loaded. */
  setLocale: (locale: Locale) => Promise<void>;
  t: Translate;
};
type Scope = I18n & { namespaces: Namespace[]; korean: Record<string, unknown> };

const I18nContext = createContext<Scope | null>(null);

/**
 * Root (app/layout.tsx) or nested (a route layout). `messages` = the Korean namespaces to add.
 * Tests may pass every namespace at once.
 */
export function I18nProvider({ messages, children }: { messages: Bundle; children: ReactNode }) {
  const parent = useContext(I18nContext);
  // The server (and the first browser render) use Korean; then the saved choice applies.
  const wanted = useSyncExternalStore(subscribe, readLocale, () => "ko" as Locale);
  const version = useSyncExternalStore(subscribeMessages, messagesVersion, messagesVersion);

  const namespaces = useMemo(
    () => [...new Set([...(parent?.namespaces ?? []), ...(Object.keys(messages) as Namespace[])])],
    [parent?.namespaces, messages],
  );
  const korean = useMemo(() => Object.assign({}, parent?.korean, ...Object.values(messages)), [parent?.korean, messages]);
  const englishReady = namespaces.every((ns) => isLoaded("en", ns));
  const locale: Locale = wanted === "en" && englishReady ? "en" : "ko";

  // translate() outside React (API errors) reads the shared store, so add our Korean to it.
  useEffect(() => registerMessages("ko", messages), [messages]);
  useEffect(() => {
    if (wanted === "en" && !englishReady) void loadEnglish(namespaces);
  }, [wanted, englishReady, namespaces]);
  useEffect(() => {
    if (!parent) document.documentElement.lang = locale;
  }, [parent, locale]);

  const t = useCallback(
    (key: MessageKey, params?: Params) => {
      const text = (locale === "en" ? lookup(loadedMessages("en"), key) : undefined) ?? lookup(korean, key);
      if (text === undefined && process.env.NODE_ENV !== "production") {
        console.error(`i18n: "${key}" is not loaded here. Add its namespace to the route's <I18nProvider>.`);
      }
      return format(text ?? key, params);
    },
    // `version` changes when an English part arrives, so t() is rebuilt and readers re-render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [locale, korean, version],
  );
  const setLocale = useCallback(
    async (next: Locale) => {
      writeLocale(next);
      if (next === "en") await loadEnglish(namespaces);
    },
    [namespaces],
  );
  const value = useMemo(() => ({ locale, setLocale, t, namespaces, korean }), [locale, setLocale, t, namespaces, korean]);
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

const DAY_WORDS = { ko: { today: "오늘", yesterday: "어제" }, en: { today: "Today", yesterday: "Yesterday" } } as const;

/** "오늘" / "어제" / "12월 7일" (this year) / "2025년 12월 7일". */
export function formatDay(iso: string, locale: Locale, now: Date = new Date()): string {
  const date = new Date(iso);
  const days = daysAgo(date, now);
  // Plain constants (not t()): dates are also formatted while the server renders, before any
  // dictionary is in the shared store.
  if (days === 0) return DAY_WORDS[locale].today;
  if (days === 1) return DAY_WORDS[locale].yesterday;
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
