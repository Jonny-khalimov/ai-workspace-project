/**
 * One small fetch helper for the FastAPI backend. Every call sends the user's Supabase
 * access token; the backend runs the query AS that user, so RLS decides what comes back.
 */

import { readLocale, translate } from "@/lib/i18n";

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
  // A proxy or the hosting platform answered instead of our API (no JSON body): the API is down.
  if (!d && status >= 502 && status <= 504) return translate(locale, "errors.network");
  return null;
}

/** FastAPI errors: {"detail": "..."} or {"detail": {"message", "code"?, "document_id"?, "retry_after"?}}. */
export function toApiError(status: number, body: unknown): ApiError {
  const raw = (body as { detail?: unknown } | null)?.detail;
  const detail = raw && typeof raw === "object" && "message" in raw ? (raw as ErrorDetail) : null;
  const friendly = friendlyMessage(status, detail);
  if (friendly) {
    const code = detail?.code ?? (status === 429 ? "rate_limited" : status >= 502 && status <= 504 ? "network" : undefined);
    return new ApiError(friendly, status, code, undefined, detail?.limit);
  }
  if (typeof raw === "string") return new ApiError(raw, status);
  if (detail) return new ApiError(detail.message, status, detail.code, detail.document_id);
  // FastAPI request validation: {"detail": [{"loc": ["body", "team_id"], "msg": "..."}]}
  if (Array.isArray(raw) && raw.length) {
    const reasons = raw.map((e: { loc?: unknown[]; msg?: string }) => `${String(e.loc?.at(-1) ?? "?")}: ${e.msg ?? "invalid"}`);
    return new ApiError(`Invalid request (${reasons.join("; ")})`, status, "validation_error");
  }
  if (status >= 500) return new ApiError(translate(readLocale(), "errors.server"), status, "server_error");
  return new ApiError(`Request failed (HTTP ${status})`, status);
}

/** How long we wait for the server to START answering (a stream may then run longer). */
export const DEFAULT_TIMEOUT_MS = 60_000;
/** Uploads that the AI reads before answering (career, lease, hiring). */
export const SLOW_TIMEOUT_MS = 180_000;

/** A network failure or a timeout, as an ApiError with a message in the user's language. */
export function networkError(cause: unknown, kind: "network" | "timeout" = "network"): ApiError {
  // The real reason is for developers only: it goes to the console, never on the screen.
  console.error(`[api] ${kind} error:`, cause);
  return new ApiError(translate(readLocale(), kind === "timeout" ? "errors.timeout" : "errors.network"), 0, kind);
}

/**
 * fetch() for our API. When the API is unreachable (stopped, offline, CORS, DNS) or does not start
 * answering within `timeoutMs`, it throws a translated ApiError instead of the browser's raw
 * "TypeError: Failed to fetch". A cancel by the caller's own signal (the chat's Stop button) is
 * passed through unchanged, so callers can still tell it apart.
 */
export async function apiFetch(url: string, init: RequestInit = {}, timeoutMs = DEFAULT_TIMEOUT_MS): Promise<Response> {
  const controller = new AbortController();
  const callerSignal = init.signal;
  const onCallerAbort = () => controller.abort(callerSignal?.reason);
  if (callerSignal?.aborted) onCallerAbort();
  callerSignal?.addEventListener("abort", onCallerAbort, { once: true });
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);
  try {
    return await fetch(url, { ...init, signal: controller.signal });
  } catch (err) {
    if (callerSignal?.aborted) throw err;
    throw networkError(err, timedOut ? "timeout" : "network");
  } finally {
    // Only the wait for the first byte is limited: reading a long stream afterwards is fine.
    clearTimeout(timer);
  }
}

/** The current access token (supabase-js refreshes it when it is about to expire). */
export async function getToken(): Promise<string> {
  // Loaded on first use, so public pages that only import API helpers stay small.
  const { createClient } = await import("@/lib/supabase/client");
  const { data } = await createClient().auth.getSession();
  if (!data.session) throw new ApiError("Your session expired. Please log in again.", 401, "session_expired");
  return data.session.access_token;
}

type RequestOptions = Omit<RequestInit, "body"> & { json?: unknown; auth?: boolean };

/** JSON request. `json` is sent as the body; `auth: false` for public endpoints. */
export async function api<T>(path: string, { json, auth = true, headers, ...init }: RequestOptions = {}): Promise<T> {
  const res = await apiFetch(`${API_URL}${path}`, {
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

/**
 * The text to show for an error. Only our own ApiError messages are shown: they are written for
 * users (and translated where it matters). Anything else (a browser TypeError, a JSON SyntaxError,
 * a bug) is logged for developers and replaced by a friendly message.
 */
export function errorMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError && err.message) return err.message;
  console.error("[ui] unexpected error:", err);
  // fetch() outside apiFetch, or a stream that broke halfway: the connection is the problem.
  if (err instanceof TypeError) return translate(readLocale(), "errors.network");
  return fallback;
}

/** True when the API could not be reached at all (the page can offer "Retry"). */
export function isNetworkError(err: unknown): boolean {
  return err instanceof ApiError && (err.code === "network" || err.code === "timeout");
}
