/**
 * Admin dashboard API (Step 13). Every endpoint is admin-only: the API returns 403 for members,
 * and the database refuses them again. All question/answer text arrives already PII-masked.
 */

import { api, query } from "@/lib/api";

export type Filters = { from: string; to: string; teamId: string | null };

export type AnswerStatusCounts = { complete: number; not_found: number; stopped: number; error: number };

export type Kpis = {
  questions: number;
  active_users: number;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  cache_hit_rate: number | null;
  thumbs_up: number;
  thumbs_down: number;
  thumbs_up_rate: number | null;
  feedback_rate: number | null;
  estimated_cost_usd: number;
  cost_per_question_usd: number | null;
  tokens_in: number;
  tokens_out: number;
  status: AnswerStatusCounts;
  documents?: number;
  chunks?: number;
};

export type Overview = {
  range: { from: string; to: string };
  previous_range: { from: string; to: string };
  kpis: Kpis;
  previous: Kpis;
  change: Partial<Record<keyof Kpis, number | null>>;
};

export type Metric = "questions" | "latency" | "cost" | "errors";
export type Point = { day: string } & Record<string, number | null | string>;
export type Timeseries = { metric: Metric; series: string[]; points: Point[] };

export type ModelRow = {
  provider: string;
  model: string;
  attempts: number;
  ok: number;
  fallbacks: number;
  errors: number;
  rate_limited: number;
  stopped: number;
  avg_latency_ms: number;
  tokens_in: number;
  tokens_out: number;
  cost_usd: number;
  share: number | null;
  fallback_rate: number | null;
  error_rate: number | null;
};
export type Models = { total_calls: number; fallback_rate: number | null; error_rate: number | null; models: ModelRow[] };

export type QuotaRow = {
  provider: string;
  model: string;
  day: string;
  requests: number;
  requests_per_day: number | null;
  tokens: number;
  tokens_per_day: number | null;
  audio_seconds: number; // Feature 3: speech-to-text models are limited in seconds of audio
  audio_seconds_per_day: number | null;
  ratio: number | null;
};
export type Quota = { models: QuotaRow[]; cap_ratio: number; warning_ratio: number };

export type Alerts = {
  quota: { provider: string; model: string; ratio: number | null }[];
  error_rate: { calls: number; failed: number; rate: number | null; threshold: number; alert: boolean };
};

export type UnansweredGroup = { question: string; count: number; last_asked: string; examples: string[] };
export type Unanswered = { total_not_found: number; groups: UnansweredGroup[] };

export type FeedbackItem = {
  message_id: string;
  created_at: string;
  model: string | null;
  status: string;
  question: string;
  answer: string;
  comment: string | null;
};

export type LlmCall = {
  task: string;
  provider: string;
  model: string;
  status: string;
  attempt: number;
  fallback_used: boolean;
  latency_ms: number;
  tokens_in: number;
  tokens_out: number;
  cost_usd: number;
};
export type SlowItem = {
  message_id: string;
  created_at: string;
  question: string;
  status: string;
  model: string | null;
  latency_ms: number;
  cache_hit: boolean;
  cost_usd: number | null;
  request_id: string | null;
  timings_ms: Record<string, number>;
  llm_calls: LlmCall[];
};

export type DocumentProblem = {
  id: string;
  team_id: string;
  title: string;
  status: string;
  embedding_status: string;
  injection_flagged_chunks: number;
  error_message: string | null;
  chunks: number;
  updated_at: string;
  problems: string[];
};

export type SecurityEvent = {
  id: string;
  created_at: string;
  type: string;
  severity: "info" | "warning" | "critical";
  details: Record<string, unknown>;
};

const qs = (f: Filters, extra: Record<string, string | number> = {}) =>
  query({ from: f.from, to: f.to, team_id: f.teamId, ...extra });

export const getOverview = (f: Filters) => api<Overview>(`/admin/metrics/overview${qs(f)}`);
export const getTimeseries = (f: Filters, metric: Metric) =>
  api<Timeseries>(`/admin/metrics/timeseries${qs(f, { metric, interval: "day" })}`);
export const getModels = (f: Filters) => api<Models>(`/admin/metrics/models${qs(f)}`);
export const getQuota = () => api<Quota>("/admin/metrics/quota");
export const getAlerts = () => api<Alerts>("/admin/metrics/alerts");
export const getUnanswered = (f: Filters) => api<Unanswered>(`/admin/metrics/unanswered${qs(f, { limit: 10 })}`);
export const getFeedback = (f: Filters) =>
  api<{ items: FeedbackItem[] }>(`/admin/metrics/feedback${qs(f, { limit: 20 })}`);
export const getSlow = (f: Filters) => api<{ items: SlowItem[] }>(`/admin/metrics/slow${qs(f, { limit: 10 })}`);
export const getDocumentHealth = (teamId: string | null) =>
  api<{ items: DocumentProblem[] }>(`/admin/metrics/documents${query({ team_id: teamId })}`);
export const getSecurityEvents = () => api<SecurityEvent[]>("/admin/security-events?limit=20");

/** The public lease checker: counts only. Nothing here says what was analyzed or by whom. */
export type LeaseUsage = {
  series: ({ day: string } & Record<"analyses" | "questions" | "refused", number>)[];
  totals: Record<
    "analyses" | "analyses_failed" | "checks" | "questions" | "exports" | "rate_limited" | "turnstile_failed" | "injection_flagged",
    number
  >;
  /** `quota`: calls that the service refused because our daily quota was used up. */
  data_apis: { name: string; calls: number; errors: number; quota: number }[];
};
export const getLeaseUsage = (f: Filters) => api<LeaseUsage>(`/admin/metrics/lease${query({ from: f.from, to: f.to })}`);
