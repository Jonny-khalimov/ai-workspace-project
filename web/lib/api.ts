/**
 * One small fetch helper for the FastAPI backend. Every call sends the user's Supabase
 * access token; the backend runs the query AS that user, so RLS decides what comes back.
 */

import { readLocale, translate } from "@/lib/i18n";
import { createClient } from "@/lib/supabase/client";

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
    /** Machine-readable reason from the backend, e.g. "last_admin" (for translated messages). */
    public code?: string,
    public documentId?: string,
    /** Which request limit was reached (429), e.g. "lease_ip_day". */
    public limit?: string,
  ) {
    super(message);
  }
}

type ErrorDetail = { message: string; code?: string; document_id?: string; retry_after?: number; request_id?: string; limit?: string };

/** Step 11: errors every page can hit get a message in the user's language. */
function friendlyMessage(status: number, d: ErrorDetail | null): string | null {
  const locale = readLocale();
  if (status === 429 || d?.code === "rate_limited") {
    const seconds = Math.max(1, Math.round(d?.retry_after ?? 60));
    return seconds > 120
      ? translate(locale, "errors.rateLimitedLong", { minutes: Math.ceil(seconds / 60) })
      : translate(locale, "errors.rateLimited", { seconds });
  }
  if (status === 413 || d?.code === "body_too_large") return translate(locale, "errors.tooLarge");
  if (d?.code === "internal_error") return translate(locale, "errors.internal", { id: d.request_id ?? "-" });
  return null;
}

/** FastAPI errors: {"detail": "..."} or {"detail": {"message", "code"?, "document_id"?, "retry_after"?}}. */
export function toApiError(status: number, body: unknown): ApiError {
  const raw = (body as { detail?: unknown } | null)?.detail;
  const detail = raw && typeof raw === "object" && "message" in raw ? (raw as ErrorDetail) : null;
  const friendly = friendlyMessage(status, detail);
  if (friendly) {
    return new ApiError(friendly, status, detail?.code ?? (status === 429 ? "rate_limited" : undefined), undefined, detail?.limit);
  }
  if (typeof raw === "string") return new ApiError(raw, status);
  if (detail) return new ApiError(detail.message, status, detail.code, detail.document_id);
  // FastAPI request validation: {"detail": [{"loc": ["body", "team_id"], "msg": "..."}]}
  if (Array.isArray(raw) && raw.length) {
    const reasons = raw.map((e: { loc?: unknown[]; msg?: string }) => `${String(e.loc?.at(-1) ?? "?")}: ${e.msg ?? "invalid"}`);
    return new ApiError(`Invalid request (${reasons.join("; ")})`, status, "validation_error");
  }
  return new ApiError(`Request failed (HTTP ${status})`, status);
}

/** The current access token (supabase-js refreshes it when it is about to expire). */
export async function getToken(): Promise<string> {
  const { data } = await createClient().auth.getSession();
  if (!data.session) throw new ApiError("Your session expired. Please log in again.", 401, "session_expired");
  return data.session.access_token;
}

type RequestOptions = Omit<RequestInit, "body"> & { json?: unknown; auth?: boolean };

/** JSON request. `json` is sent as the body; `auth: false` for public endpoints. */
export async function api<T>(path: string, { json, auth = true, headers, ...init }: RequestOptions = {}): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: {
      ...(auth ? { Authorization: `Bearer ${await getToken()}` } : {}),
      ...(json !== undefined ? { "Content-Type": "application/json" } : {}),
      ...headers,
    },
    body: json !== undefined ? JSON.stringify(json) : undefined,
    cache: "no-store",
  });
  if (!res.ok) throw toApiError(res.status, await res.json().catch(() => null));
  return (res.status === 204 ? undefined : await res.json()) as T;
}

/** Query string from an object, skipping empty values. */
export function query(params: Record<string, string | number | boolean | null | undefined>): string {
  const entries = Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== "");
  return entries.length ? `?${new URLSearchParams(entries.map(([k, v]) => [k, String(v)]))}` : "";
}

export function errorMessage(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback;
}
