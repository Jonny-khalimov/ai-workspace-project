/**
 * Step 10: agent runs. Types of the extra SSE events (agent_step, tool_result,
 * approval_required) and the approval / download endpoints.
 */

import { API_URL, api, apiFetch, getToken, toApiError } from "@/lib/api";
import { type ChatEvent, type Citation, streamEvents } from "@/lib/chat";

export type AgentStep = {
  id: string;
  tool: string;
  label: string;
  args_summary: string;
  duration_ms: number;
  ok: boolean;
  error: string | null;
  summary?: string;
  status?: "running" | "ok" | "error";
};

export type EmailPayload = {
  to: string[];
  subject: string;
  body: string;
  attach_report_id?: string | null;
  attach_report_title?: string | null;
};

export type CalendarPayload = {
  title: string;
  start: string; // ISO with +09:00
  end: string;
  attendees: string[];
  description: string;
  send_invite: boolean;
};

/** Step 11: the run read text the injection scanner flagged (or could not scan yet). */
export type ActionRisk = { flagged_sources: number; unscanned_sources: number; documents: string[] };

export type Approval = {
  action_id: string;
  type: "send_email" | "create_calendar_event";
  payload: EmailPayload | CalendarPayload;
  expires_at: string;
  run_id: string;
  risk?: ActionRisk | null;
  final?: boolean; // UI only: payload is the decided (maybe edited) one from the server
};

export type CompareChange = {
  label: string;
  type: "added" | "removed" | "changed";
  type_label: string;
  old: string;
  new: string;
  description: string;
  citations: number[];
  sources: Citation[]; // old and/or new article, for links
};

export type Artifact =
  | { kind: "report"; report_id: string; title: string; markdown: string; citations: Citation[] }
  | {
      kind: "compare";
      doc_a: { id: string; title: string };
      doc_b: { id: string; title: string };
      changes: CompareChange[];
      table: string;
    }
  | { kind: "summary"; document_id: string; title: string; cached: boolean; partial: boolean }
  | {
      kind: "action";
      action_id: string;
      type: Approval["type"];
      status: ActionStatus;
      result?: Record<string, unknown>;
      error?: string | null;
    };

export type ActionStatus = "pending" | "approved" | "rejected" | "expired" | "executed" | "failed";

export type AgentInfo = {
  run_id: string;
  status: string;
  steps: AgentStep[];
  artifacts: Artifact[];
  approval?: Approval;
  llm_calls?: number;
  models?: string[];
};

export type ActionOut = {
  id: string;
  run_id: string;
  type: Approval["type"];
  status: ActionStatus;
  proposed_payload: EmailPayload | CalendarPayload;
  final_payload: (EmailPayload | CalendarPayload) | null;
  expires_at: string;
  decided_at: string | null;
  executed_at: string | null;
  result: Record<string, unknown> | null;
  error: string | null;
  risk: ActionRisk | null;
};

export type Recipient = { user_id: string; full_name: string | null; email: string; is_me: boolean };

export type AgentSettings = { email_provider: "mailpit" | "smtp" | "resend" | "demo"; email_from: string; mailpit_url: string | null };

export const getAction = (id: string) => api<ActionOut>(`/agent/actions/${id}`);
export const listRecipients = () => api<Recipient[]>("/agent/recipients");
export const getAgentSettings = () => api<AgentSettings>("/agent/settings");

/** Approve (maybe with edits): the server validates again, then streams the rest of the run.
 * `acknowledgeRisk`: the user saw the injection warning; the server refuses a risky action without it. */
export function approveAction(
  id: string,
  editedPayload: EmailPayload | CalendarPayload | null,
  onEvent: (e: ChatEvent) => void,
  signal: AbortSignal,
  acknowledgeRisk = false,
): Promise<void> {
  return streamEvents(
    `/agent/actions/${id}/approve`,
    { edited_payload: editedPayload, acknowledge_risk: acknowledgeRisk },
    onEvent,
    signal,
  );
}

export function rejectAction(id: string, onEvent: (e: ChatEvent) => void, signal: AbortSignal): Promise<void> {
  return streamEvents(`/agent/actions/${id}/reject`, {}, onEvent, signal);
}

/** Download an authenticated file (the browser can't add the Authorization header to a plain link). */
export async function downloadFile(path: string, fallbackName: string): Promise<void> {
  const res = await apiFetch(`${API_URL}${path}`, { headers: { Authorization: `Bearer ${await getToken()}` } });
  if (!res.ok) throw toApiError(res.status, await res.json().catch(() => null));
  const disposition = res.headers.get("Content-Disposition") ?? "";
  const match = disposition.match(/filename\*=UTF-8''([^;]+)/);
  const name = match ? decodeURIComponent(match[1]) : fallbackName;
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export const downloadReport = (reportId: string) => downloadFile(`/agent/reports/${reportId}/docx`, "report.docx");
export const downloadIcs = (actionId: string) => downloadFile(`/agent/actions/${actionId}/ics`, "event.ics");
