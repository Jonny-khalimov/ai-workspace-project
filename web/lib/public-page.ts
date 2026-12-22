/** What the two public pages (/lease and /career) share: a login is optional, files go out as a form. */

import { API_URL, apiFetch, SLOW_TIMEOUT_MS, toApiError } from "@/lib/api";
import type { Locale } from "@/lib/i18n";
import { hasSessionCookie } from "@/lib/session-hint";

/** Every text of a report comes in both languages, so switching needs no new request. */
export type Text = { ko: string; en: string };
export const pick = (text: Text, locale: Locale) => text[locale];

/**
 * The user's token, or null for an anonymous visitor. Anonymous visitors (most of them) never
 * download the Supabase client: without a session cookie there is no token to read.
 */
export async function optionalToken(): Promise<string | null> {
  if (!hasSessionCookie()) return null;
  const { createClient } = await import("@/lib/supabase/client");
  const { data } = await createClient().auth.getSession();
  return data.session?.access_token ?? null;
}

export async function authHeader(): Promise<Record<string, string>> {
  const token = await optionalToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export async function postForm(path: string, form: FormData): Promise<Response> {
  const res = await apiFetch(`${API_URL}${path}`, { method: "POST", body: form, headers: await authHeader(), cache: "no-store" }, SLOW_TIMEOUT_MS);
  if (!res.ok) throw toApiError(res.status, await res.json().catch(() => null));
  return res;
}

export function saveFile(file: File): void {
  const url = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = url;
  link.download = file.name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}
