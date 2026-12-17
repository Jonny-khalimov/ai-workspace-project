/**
 * The public lease API. It works without a login; with one, the token is sent too (higher limits).
 */

import { api, API_URL, ApiError, toApiError } from "@/lib/api";
import { type Locale, type MessageKey, readLocale, translate } from "@/lib/i18n";
import type { Answer, ChatTurn, Extraction, Facts, SignedReport } from "@/lib/lease/types";
import { createClient } from "@/lib/supabase/client";

/** The user's token, or null for an anonymous visitor. */
export async function optionalToken(): Promise<string | null> {
  const { data } = await createClient().auth.getSession();
  return data.session?.access_token ?? null;
}

async function authHeader(): Promise<Record<string, string>> {
  const token = await optionalToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

const MESSAGES: Record<string, MessageKey> = {
  consent_required: "lease.errors.consent",
  invalid_file: "lease.errors.file",
  lease_not_configured: "lease.errors.unavailable",
  turnstile_failed: "lease.errors.turnstile",
  turnstile_unavailable: "lease.errors.turnstile",
  not_a_contract: "lease.errors.notContract",
  not_a_registry: "lease.errors.notRegistry",
  lease_ai_busy: "lease.errors.busy",
  lease_session_expired: "lease.errors.expired",
};

/** Daily limits: "try again tomorrow" is more useful than a number of minutes. */
const LIMITS: Record<string, MessageKey> = {
  lease_ip_day: "lease.errors.limitIp",
  lease_user_day: "lease.errors.limitUser",
  lease_total_day: "lease.errors.limitTotal",
  lease_ask_ip_day: "lease.errors.limitAsk",
  lease_ask_user_day: "lease.errors.limitAsk",
  lease_ask_total_day: "lease.errors.limitTotal",
  lease_session_checks: "lease.errors.limitChecks",
};

/** A message for the visitor, in the page's language. */
export function leaseError(err: unknown): string {
  const locale = readLocale();
  if (err instanceof ApiError) {
    const key = (err.limit && LIMITS[err.limit]) || (err.code && MESSAGES[err.code]);
    if (key) return translate(locale, key);
    if (err.status === 429 || err.status === 413) return err.message; // already translated in lib/api.ts
  }
  return translate(locale, err instanceof TypeError ? "lease.errors.network" : "lease.errors.other");
}

async function postForm(path: string, form: FormData): Promise<Response> {
  const res = await fetch(`${API_URL}${path}`, { method: "POST", body: form, headers: await authHeader(), cache: "no-store" });
  if (!res.ok) throw toApiError(res.status, await res.json().catch(() => null));
  return res;
}

export async function extractFacts(pages: Blob[], registry: Blob[], turnstileToken: string): Promise<Extraction> {
  const form = new FormData();
  form.append("consent", "true");
  form.append("turnstile_token", turnstileToken);
  pages.forEach((page, i) => form.append("pages", page, `contract-${i + 1}.jpg`));
  registry.forEach((page, i) => form.append("registry", page, `registry-${i + 1}.jpg`));
  return (await postForm("/lease/extract", form)).json() as Promise<Extraction>;
}

export const checkFacts = ({ session, contract, contract_meta, registry, registry_meta }: Facts) =>
  api<SignedReport>("/lease/check", {
    method: "POST",
    auth: false,
    json: { session, contract, contract_meta, registry, registry_meta },
  });

export const askQuestion = async (signed: SignedReport, question: string, language: Locale, history: ChatTurn[]) =>
  api<Answer>("/lease/ask", {
    method: "POST",
    auth: false,
    headers: await authHeader(),
    json: { report: signed.report, signature: signed.signature, question, language, history },
  });

/** `pages`: the redacted pages, to append the contract to the PDF (only for "save to my documents"). */
export async function exportReport(signed: SignedReport, format: "pdf" | "docx", language: Locale, pages: Blob[] = []): Promise<File> {
  const form = new FormData();
  form.append("signed", JSON.stringify({ report: signed.report, signature: signed.signature }));
  form.append("format", format);
  form.append("language", language);
  pages.forEach((page, i) => form.append("pages", page, `contract-${i + 1}.jpg`));
  const blob = await (await postForm("/lease/export", form)).blob();
  return new File([blob], `lease-report-${signed.report.created_at.slice(0, 10)}.${format}`, { type: blob.type });
}
