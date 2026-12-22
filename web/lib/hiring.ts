/** Typed calls to the FastAPI /hiring endpoints (admins and members with the "hiring" permission). */

import { downloadFile } from "@/lib/agent";
import { api, API_URL, ApiError, apiFetch, errorMessage, getToken, query, SLOW_TIMEOUT_MS, toApiError } from "@/lib/api";
import type { EducationLevel, Line, MatchResult, PortfolioReview, Profile, Question, Requirement } from "@/lib/career/types";
import type { Locale, MessageKey, Translate } from "@/lib/i18n";
import type { Text } from "@/lib/public-page";

/** What HR can edit of an opening. */
export type OpeningFields = {
  title: string;
  description: string;
  criteria: Requirement[];
  min_years: number | null;
  education: EducationLevel;
  portfolio_weight: number;
};
export type Opening = OpeningFields & {
  id: string;
  status: "open" | "closed";
  closed_at: string | null;
  delete_on: string | null;
  applicants: number;
  processing: number;
  needs_rescore: boolean;
  created_at: string;
};
export type Extracted = Pick<OpeningFields, "title" | "criteria" | "min_years" | "education"> & { blocked: string[] };

/** One line of the ranking: a number, never a name. */
export type ApplicantRow = {
  id: string;
  number: number;
  status: "processing" | "ready" | "failed";
  error_code: string | null;
  total: number;
  match: MatchResult;
  has_links: boolean;
  injection_flagged: boolean;
  created_at: string;
};
export type Applicant = ApplicantRow & {
  opening_id: string;
  opening_title: string;
  lines: Line[];
  removed: string[];
  profile: Profile | null;
  portfolio: PortfolioReview | null;
  summary: { summary: Text; strengths: Text[]; gaps: Text[]; by_ai: boolean } | null;
  questions: Question[] | null;
  banner: Text;
  ai_label: Text;
};
export type Identity = { full_name: string | null; emails: string[]; phones: string[]; links: string[] };
export type UploadResult = { added: number[]; rejected: { filename: string; message: string }[] };

export const AUDIT_ACTIONS = [
  "uploaded",
  "viewed",
  "revealed",
  "rescored",
  "exported",
  "deleted",
  "opening_created",
  "criteria_changed",
  "opening_closed",
  "opening_reopened",
  "opening_deleted",
] as const;
export type AuditEntry = {
  id: number;
  created_at: string;
  action: (typeof AUDIT_ACTIONS)[number];
  actor_name: string | null;
  by_system: boolean;
  opening_id: string | null;
  opening_title: string | null;
  applicant_number: number | null;
};
export type HiringInfo = {
  reviewed_on: string;
  retention_days: number;
  max_files: number;
  max_file_mb: number;
  notes: { id: string; text: Text; sources: { title_ko: string; title_en: string; article: string; url: string }[] }[];
};

export const getHiringInfo = () => api<HiringInfo>("/hiring/info");
export const extractCriteria = (description: string) => api<Extracted>("/hiring/criteria", { method: "POST", json: { description } });
export const listOpenings = () => api<Opening[]>("/hiring/openings");
export const getOpening = (id: string) => api<Opening>(`/hiring/openings/${id}`);
export const createOpening = (json: OpeningFields) => api<Opening>("/hiring/openings", { method: "POST", json });
export const updateOpening = (id: string, json: Partial<OpeningFields> & { status?: Opening["status"] }) =>
  api<Opening>(`/hiring/openings/${id}`, { method: "PATCH", json });
export const deleteOpening = (id: string) => api<void>(`/hiring/openings/${id}`, { method: "DELETE" });
export const listApplicants = (openingId: string) => api<ApplicantRow[]>(`/hiring/openings/${openingId}/applicants`);
export const rescore = (openingId: string) => api<ApplicantRow[]>(`/hiring/openings/${openingId}/rescore`, { method: "POST" });
export const getApplicant = (id: string) => api<Applicant>(`/hiring/applicants/${id}`);
export const deleteApplicant = (id: string) => api<void>(`/hiring/applicants/${id}`, { method: "DELETE" });
export const revealApplicant = (id: string) => api<Identity>(`/hiring/applicants/${id}/identity`, { method: "POST" });
export const listAudit = (openingId?: string) => api<AuditEntry[]>(`/hiring/audit${query({ opening_id: openingId, limit: 100 })}`);
export const exportApplicant = (a: Pick<Applicant, "id" | "number">, format: "pdf" | "docx", language: Locale) =>
  downloadFile(`/hiring/applicants/${a.id}/export${query({ format, language })}`, `applicant-${a.number}.${format}`);

/** `links`: one entry per file, in the same order ("" = none). */
export async function uploadApplicants(openingId: string, files: File[], links: string[]): Promise<UploadResult> {
  const form = new FormData();
  form.append("opening_id", openingId);
  form.append("consent", "true");
  files.forEach((file, i) => {
    form.append("files", file);
    form.append("links", links[i]?.trim() || " ");
  });
  const res = await apiFetch(
    `${API_URL}/hiring/applicants`,
    { method: "POST", body: form, headers: { Authorization: `Bearer ${await getToken()}` } },
    SLOW_TIMEOUT_MS,
  );
  if (!res.ok) throw toApiError(res.status, await res.json().catch(() => null));
  return (await res.json()) as UploadResult;
}

const ERRORS = [
  "not_hiring",
  "opening_not_found",
  "applicant_not_found",
  "opening_closed",
  "protected_criterion",
  "consent_required",
  "too_many_files",
  "hiring_ai_busy",
];

export function hiringError(err: unknown, t: Translate): string {
  if (err instanceof ApiError && err.code && ERRORS.includes(err.code)) return t(`hiring.errors.${err.code}` as MessageKey);
  return errorMessage(err, t("common.unknownError"));
}
