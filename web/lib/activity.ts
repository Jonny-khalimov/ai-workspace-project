/** Activity notifications: what admins (and, for their own meetings, members) read, and what the login/logout code reports. */

import { api, query } from "@/lib/api";

export const ACTIVITY_TYPES = [
  "member_signed_up",
  "member_logged_in",
  "member_logged_out",
  "member_deleted_profile",
  "signup_failed",
  "login_failed",
  "key_emailed",
  "key_email_failed",
  "key_revoked",
  "meeting_processed",
  "meeting_failed",
  "applicants_processed",
  "applicants_failed",
] as const;
export type ActivityType = (typeof ACTIVITY_TYPES)[number];

export type ActivityEvent = {
  id: string;
  created_at: string;
  type: ActivityType;
  failed: boolean;
  unread: boolean;
  user_id: string | null;
  name: string | null;
  actor_name: string | null;
  /** Full for members, masked (h***@example.com) for everyone else. */
  email: string | null;
  reason: string | null;
  reason_ko: string | null;
  reason_en: string | null;
  /** client = reported by the visitor's browser; the server can't prove it. */
  source: "server" | "database" | "client";
  device: string | null;
  request_id: string | null;
  /** meeting_processed / meeting_failed; null when the meeting was deleted or is private. */
  meeting_id: string | null;
  meeting_title: string | null;
  /** applicants_processed / applicants_failed; null when the opening was deleted. */
  opening_id: string | null;
  opening_title: string | null;
};

export type ActivityFilters = {
  type?: ActivityType | null;
  userId?: string | null;
  result?: "ok" | "failed" | null;
  from?: string;
  to?: string;
  limit?: number;
  offset?: number;
};

export const listActivity = ({ userId, ...filters }: ActivityFilters = {}) =>
  api<{ total: number; items: ActivityEvent[] }>(`/activity${query({ ...filters, user_id: userId })}`);
export const getUnreadCount = () => api<{ count: number }>("/activity/unread").then((r) => r.count);

export type ActivitySettings = { notify_failed_signups: boolean };
export const getActivitySettings = () => api<ActivitySettings>("/activity/settings");
export const saveActivitySettings = (json: ActivitySettings) =>
  api<ActivitySettings>("/activity/settings", { method: "PATCH", json });

/** The bell and the activity page both show the unread state: this event keeps them in step. */
export const ACTIVITY_READ_EVENT = "activity-read";
export async function markAllRead(): Promise<void> {
  await api<void>("/activity/read", { method: "POST" });
  window.dispatchEvent(new Event(ACTIVITY_READ_EVENT));
}

// --- reports. They must never get in the user's way: no error is shown, nothing waits long. ---

/** Login happens between this browser and Supabase, so our server only learns of a failure from here. */
export function reportLoginFailed(email: string, code: string | undefined): void {
  void api<void>("/activity/login-failed", {
    method: "POST",
    json: { email, code: code ?? "unknown" },
    auth: false,
    keepalive: true,
  }).catch(() => undefined);
}

/** Called BEFORE signing out: the token is still valid then and proves who is logging out. */
export async function reportLogout(): Promise<void> {
  await api<void>("/activity/logout", { method: "POST", signal: AbortSignal.timeout(2000) }).catch(() => undefined);
}
