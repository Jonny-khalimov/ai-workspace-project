/** The public career API. It works without a login; with one, the token is sent too (higher limits). */

import { api, ApiError, isNetworkError } from "@/lib/api";
import type { Answer, SignedReport } from "@/lib/career/types";
import { type Locale, type MessageKey, readLocale, translate } from "@/lib/i18n";
import { authHeader, postForm } from "@/lib/public-page";

const MESSAGES: Record<string, MessageKey> = {
  consent_required: "career.errors.consent",
  invalid_file: "career.errors.file",
  career_not_configured: "career.errors.unavailable",
  turnstile_failed: "career.errors.turnstile",
  turnstile_unavailable: "career.errors.turnstile",
  not_a_posting: "career.errors.notPosting",
  career_ai_busy: "career.errors.busy",
  career_session_expired: "career.errors.expired",
  invalid_report: "career.errors.expired",
};

/** Daily limits: "try again tomorrow" is more useful than a number of minutes. */
const LIMITS: Record<string, MessageKey> = {
  career_ip_day: "career.errors.limitPerson",
  career_user_day: "career.errors.limitPerson",
  career_total_day: "career.errors.limitTotal",
  career_ask_ip_day: "career.errors.limitAsk",
  career_ask_user_day: "career.errors.limitAsk",
  career_ask_total_day: "career.errors.limitTotal",
};

export function careerError(err: unknown): string {
  const locale = readLocale();
  if (err instanceof ApiError) {
    const key = (err.limit && LIMITS[err.limit]) || (err.code && MESSAGES[err.code]);
    if (key) return translate(locale, key);
    // Rate limits, too large, API unreachable or too slow, server errors: already translated in lib/api.ts.
    if (err.status === 429 || err.status === 413 || isNetworkError(err) || err.status >= 500) return err.message;
  }
  return translate(locale, err instanceof TypeError ? "career.errors.network" : "career.errors.other");
}

export type CareerInput = {
  resume: File | null;
  letter: File | null;
  letterText: string;
  posting: File[];
  postingText: string;
  links: string;
  portfolio: File | null;
};

export async function analyze(input: CareerInput, turnstileToken: string): Promise<SignedReport> {
  const form = new FormData();
  form.append("consent", "true");
  form.append("turnstile_token", turnstileToken);
  if (input.resume) form.append("resume", input.resume);
  if (input.letter) form.append("letter", input.letter);
  form.append("letter_text", input.letterText);
  input.posting.forEach((file) => form.append("posting", file));
  form.append("posting_text", input.postingText);
  form.append("links", input.links);
  if (input.portfolio) form.append("portfolio", input.portfolio);
  return (await postForm("/career/analyze", form)).json() as Promise<SignedReport>;
}

export const askQuestion = async (
  signed: SignedReport,
  question: string,
  language: Locale,
  history: { role: "user" | "assistant"; text: string }[],
) =>
  api<Answer>("/career/ask", {
    method: "POST",
    auth: false,
    headers: await authHeader(),
    json: { report: signed.report, signature: signed.signature, question, language, history },
  });

export async function exportReport(signed: SignedReport, format: "pdf" | "docx", language: Locale): Promise<File> {
  const form = new FormData();
  form.append("signed", JSON.stringify(signed));
  form.append("format", format);
  form.append("language", language);
  const blob = await (await postForm("/career/export", form)).blob();
  return new File([blob], `career-report-${signed.report.created_at.slice(0, 10)}.${format}`, { type: blob.type });
}
