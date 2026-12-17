/** Typed calls for team management and employee keys (admin screens + the public sign-up forms). */

import { api } from "@/lib/api";

export type Role = "admin" | "member";

export type TeamItem = { id: string; name: string; member_count: number; is_member: boolean; created_at: string };

export type Member = {
  user_id: string;
  full_name: string | null;
  email: string | null;
  role: Role;
  team_ids: string[];
  /** The "hiring" permission (admins always have access). */
  can_hire: boolean;
  created_at: string;
};

export type KeyStatus = "unused" | "used" | "expired" | "revoked";

export type WorkerKey = {
  id: string;
  full_name: string;
  email: string;
  role: Role;
  team_ids: string[];
  team_names: string[];
  created_by_name: string | null;
  used_by_name: string | null;
  used_at: string | null;
  created_at: string;
  expires_at: string;
  revoked_at: string | null;
  status: KeyStatus;
  /** null = made before keys were emailed. "sent" = the mail server accepted it. */
  email_status: "pending" | "sent" | "failed" | null;
  email_error: string | null;
  email_error_text: { ko: string; en: string } | null;
};

/** `secret` (the key) is null when the email was sent. Only a FAILED email returns it, once, to pass on by hand. */
export type WorkerKeyCreated = { key: WorkerKey; secret: string | null; url: string };

export type NewWorkerKey = { full_name: string; email: string; role: Role; team_ids: string[] };

export const listTeams = () => api<TeamItem[]>("/teams");
export const createTeam = (name: string) => api<TeamItem>("/teams", { method: "POST", json: { name } });
export const renameTeam = (id: string, name: string) => api<TeamItem>(`/teams/${id}`, { method: "PATCH", json: { name } });
export const deleteTeam = (id: string) => api<void>(`/teams/${id}`, { method: "DELETE" });
export const addMember = (teamId: string, userId: string) =>
  api<void>(`/teams/${teamId}/members/${userId}`, { method: "PUT" });
export const removeMember = (teamId: string, userId: string) =>
  api<void>(`/teams/${teamId}/members/${userId}`, { method: "DELETE" });

export const listMembers = () => api<Member[]>("/members");
export const changeRole = (userId: string, role: Role) =>
  api<void>(`/members/${userId}/role`, { method: "PATCH", json: { role } });

export const setHiring = (userId: string, allowed: boolean) =>
  api<void>(`/members/${userId}/hiring`, { method: "PATCH", json: { allowed } });

export const listWorkerKeys = () => api<WorkerKey[]>("/worker-keys");
export const createWorkerKey = (body: NewWorkerKey) =>
  api<WorkerKeyCreated>("/worker-keys", { method: "POST", json: body });
export const reissueWorkerKey = (id: string) => api<WorkerKeyCreated>(`/worker-keys/${id}/reissue`, { method: "POST" });
export const revokeWorkerKey = (id: string) => api<void>(`/worker-keys/${id}`, { method: "DELETE" });

export const getInviteLink = () => api<{ url: string }>("/invite-link");
export const regenerateInviteLink = () => api<{ url: string }>("/invite-link/regenerate", { method: "POST" });

// --- public (no login): the sign-up form ---

/** The company name behind an invite link's public id. */
export const getInvitedCompany = (publicId: string) =>
  api<{ company_name: string }>(`/invite-link/${encodeURIComponent(publicId)}`, { auth: false });

export type WorkerSignup = { key: string; email: string; company_name: string; invite_id: string | null };

/** The pre-check. Resolves = OK; any mismatch = ApiError "worker_key_invalid". */
export const checkWorkerKey = (body: WorkerSignup) =>
  api<void>("/worker-keys/check", { method: "POST", json: body, auth: false });

/** The key was fine but Supabase refused the sign-up: tell the admins why. Never shows an error. */
export function reportSignupFailed(body: WorkerSignup, code: string): void {
  void api<void>("/worker-keys/signup-failed", { method: "POST", json: { ...body, code }, auth: false, keepalive: true }).catch(
    () => undefined,
  );
}

/** Same rule as the backend (app/worker_keys.py): no 0/O/1/I/L; case, spaces and dashes are optional. */
const CODE_CHARSET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789";

export function canonicalKey(typed: string): string | null {
  const raw = typed.replace(/[-\s]/g, "").toUpperCase();
  if (raw.length !== 11 || [...raw].some((c) => !CODE_CHARSET.includes(c))) return null;
  return `${raw.slice(0, 3)}-${raw.slice(3, 7)}-${raw.slice(7)}`;
}
