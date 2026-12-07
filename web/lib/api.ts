/**
 * One small fetch helper for the FastAPI backend. Every call sends the user's Supabase
 * access token; the backend runs the query AS that user, so RLS decides what comes back.
 */

import { createClient } from "@/lib/supabase/client";

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
    /** Machine-readable reason from the backend, e.g. "last_admin" (for translated messages). */
    public code?: string,
    public documentId?: string,
  ) {
    super(message);
  }
}

/** FastAPI errors: {"detail": "..."} or {"detail": {"message", "code"?, "document_id"?}}. */
export function toApiError(status: number, body: unknown): ApiError {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") return new ApiError(detail, status);
  if (detail && typeof detail === "object" && "message" in detail) {
    const d = detail as { message: string; code?: string; document_id?: string };
    return new ApiError(d.message, status, d.code, d.document_id);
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
