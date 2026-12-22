import type { Bundle, Locale, MessageKey, Namespace, Params } from "@/lib/i18n/types";

/**
 * The text that has been loaded so far, per language, readable outside React
 * (lib/api.ts translates API errors with it). React components use useI18n() instead.
 * No "use client": server code and tests can import translate() too.
 */
type Flat = Record<string, unknown>;
const flat: Record<Locale, Flat> = { ko: {}, en: {} };
const loaded: Record<Locale, Set<Namespace>> = { ko: new Set(), en: new Set() };
const listeners = new Set<() => void>();
let version = 0;

/** Adds some namespaces of one language (namespaces already there are skipped). */
export function registerMessages(locale: Locale, bundle: Bundle): void {
  let changed = false;
  for (const [ns, messages] of Object.entries(bundle) as [Namespace, object][]) {
    if (loaded[locale].has(ns)) continue;
    Object.assign(flat[locale], messages);
    loaded[locale].add(ns);
    changed = true;
  }
  if (changed) {
    version += 1;
    listeners.forEach((l) => l());
  }
}

export const isLoaded = (locale: Locale, ns: Namespace): boolean => loaded[locale].has(ns);
export const loadedMessages = (locale: Locale): Flat => flat[locale];

/** For useSyncExternalStore: components re-render when a language part arrives. */
export function subscribeMessages(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
export const messagesVersion = (): number => version;

/** "lease.ask.send" -> the text, or undefined if that part is not loaded. */
export function lookup(dict: Flat, key: string): string | undefined {
  let node: unknown = dict;
  for (const part of key.split(".")) {
    if (typeof node !== "object" || node === null) return undefined;
    node = (node as Flat)[part];
  }
  return typeof node === "string" ? node : undefined;
}

export function format(text: string, params?: Params): string {
  return params ? text.replace(/\{(\w+)\}/g, (m, name: string) => (name in params ? String(params[name]) : m)) : text;
}

/** Text in `locale`, else Korean, else the key itself (so a gap is visible, never a crash). */
export function translate(locale: Locale, key: MessageKey, params?: Params): string {
  return format(lookup(flat[locale], key) ?? lookup(flat.ko, key) ?? key, params);
}
