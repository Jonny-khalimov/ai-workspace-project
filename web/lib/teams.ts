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
};

/** The key itself is in `secret`: shown once, the server keeps only its hash. */
export type WorkerKeyCreated = { key: WorkerKey; secret: string; url: string };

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

export const listWorkerKeys = () => api<WorkerKey[]>("/worker-keys");
export const createWorkerKey = (body: NewWorkerKey) =>
  api<WorkerKeyCreated>("/worker-keys", { method: "POST", json: body });
export const reissueWorkerKey = (id: string) => api<WorkerKeyCreated>(`/worker-keys/${id}/reissue`, { method: "POST" });
export const revokeWorkerKey = (id: string) => api<void>(`/worker-keys/${id}`, { method: "DELETE" });

/** Public (no login): the worker form's pre-check. Resolves = OK; any mismatch = ApiError "worker_key_invalid". */
export const checkWorkerKey = (key: string, email: string, companyName: string) =>
  api<void>("/worker-keys/check", { method: "POST", json: { key, email, company_name: companyName }, auth: false });

/** Public (no login): the company name for an invite link (/invite/<key>). */
export const previewWorkerKey = (key: string) =>
  api<{ organization_name: string }>("/worker-keys/preview", { method: "POST", json: { key }, auth: false });

/** Same rule as the backend (app/worker_keys.py): no 0/O/1/I/L; case, spaces and dashes are optional. */
const CODE_CHARSET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789";

export function canonicalKey(typed: string): string | null {
  const raw = typed.replace(/[-\s]/g, "").toUpperCase();
  if (raw.length !== 11 || [...raw].some((c) => !CODE_CHARSET.includes(c))) return null;
  return `${raw.slice(0, 3)}-${raw.slice(3, 7)}-${raw.slice(7)}`;
}
