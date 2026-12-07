/** Typed calls for team management and invites (admin screens + the public invite page). */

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

export type InviteStatus = "valid" | "expired" | "revoked" | "used";

export type Invite = {
  id: string;
  role: Role;
  team_ids: string[];
  team_names: string[];
  created_by_name: string | null;
  accepted_by_name: string | null;
  created_at: string;
  expires_at: string;
  status: InviteStatus;
};

export type InvitePreview = {
  organization_name: string;
  role: Role;
  team_names: string[];
  expires_at: string;
  status: InviteStatus;
};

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

export const listInvites = () => api<Invite[]>("/invites");
export const createInvite = (role: Role, teamIds: string[]) =>
  api<{ invite: Invite; url: string }>("/invites", { method: "POST", json: { role, team_ids: teamIds } });
export const revokeInvite = (id: string) => api<void>(`/invites/${id}`, { method: "DELETE" });

/** Public (no login): what the invite page shows before signup. */
export const lookupInvite = (token: string) =>
  api<InvitePreview>("/invites/lookup", { method: "POST", json: { token }, auth: false });
export const acceptInvite = (token: string) =>
  api<{ organization_id: string }>("/invites/accept", { method: "POST", json: { token } });
