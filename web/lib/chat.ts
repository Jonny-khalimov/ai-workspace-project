/**
 * Typed calls to the FastAPI chat endpoints, and a small reader for the POST /chat
 * Server-Sent Events stream. EventSource cannot POST or send an Authorization header,
 * so we read the fetch() body ourselves and split it into events.
 */

import type { AgentInfo, AgentStep, Approval, Artifact } from "@/lib/agent";
import { API_URL, api, apiFetch, getToken, toApiError } from "@/lib/api";
import type { MeetingRef } from "@/lib/meetings";

export type Citation = {
  n: number;
  chunk_id: string;
  document_id: string;
  document_title: string;
  heading_path: string[];
  page_start: number | null;
  page_end: number | null;
  snippet: string;
  meeting?: MeetingRef | null; // Feature 3: a moment in a recording (answers saved before have no field)
};

export type MessageStatus = "complete" | "stopped" | "error" | "not_found";

export type Conversation = { id: string; title: string | null; created_at: string; updated_at: string };

export type StoredMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
  status: MessageStatus;
  citations: Citation[];
  model: string | null;
  cache_hit: boolean;
  feedback: 1 | -1 | null;
  related: Citation[];
  uncited: boolean;
  agent: AgentInfo | null; // Step 10: the agent run behind this answer (steps, results, approval)
  answer_language?: "ko" | "en" | null; // Feature 2: the language this answer was written in
  created_at: string;
};

export type ChatEvent =
  | {
      event: "meta";
      data: {
        conversation_id: string;
        conversation_title?: string;
        new_conversation?: boolean;
        user_message_id?: string;
        assistant_message_id: string;
        route?: "qa" | "agent";
        run_id?: string;
        resumed?: boolean; // the continuation after an approval
        action_id?: string;
      };
    }
  | { event: "status"; data: { stage: "searching" | "generating" } }
  | { event: "sources"; data: { kind: "sources" | "related"; sources: Citation[] } }
  | { event: "token"; data: { text: string } }
  | {
      event: "citations";
      data: { content: string; citations: Citation[]; mapping: Record<string, number>; uncited: boolean };
    }
  | {
      event: "done";
      data: {
        status: MessageStatus;
        model: string | null;
        provider: string | null;
        cache_hit: boolean;
        uncited: boolean;
        tokens_in: number | null;
        tokens_out: number | null;
        cost_usd: number | null; // Step 13: TOTAL of the request (all LLM calls), see `usage`
        usage?: {
          calls: number;
          tokens_in: number;
          tokens_out: number;
          cost_usd: number;
          by_task: Record<string, { calls: number; tokens_in: number; tokens_out: number; cost_usd: number }>;
        };
        latency_ms: number;
        timings_ms: Record<string, number>;
        answer_language?: "ko" | "en";
        agent?: Omit<AgentInfo, "artifacts">;
      };
    }
  | { event: "agent_step"; data: AgentStep & { status: "running" | "ok" | "error" } }
  | { event: "tool_result"; data: { step_id: string; tool: string; summary: string; artifact: Artifact | null } }
  | { event: "approval_required"; data: Approval }
  | { event: "error"; data: { message: string; retryable: boolean } }
  | { event: "title"; data: { conversation_id: string; title: string } };

export type ChatRequest = {
  message: string;
  conversation_id?: string;
  team_id?: string;
  document_ids?: string[]; // "ask about this document"
  regenerate?: boolean; // ask the conversation's last question again, skipping the cache
  include_private?: boolean; // Feature 2: also search my private documents ("Include my documents")
};

/** Calls onEvent for every SSE event until the stream ends. Abort `signal` to stop (the server saves a partial answer). */
export function streamChat(body: ChatRequest, onEvent: (event: ChatEvent) => void, signal: AbortSignal): Promise<void> {
  return streamEvents("/chat", body, onEvent, signal);
}

/** POST `body` to `path` and read the text/event-stream answer (used by /chat and agent approvals). */
export async function streamEvents(
  path: string,
  body: unknown,
  onEvent: (event: ChatEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  const res = await apiFetch(`${API_URL}${path}`, {
    method: "POST",
    headers: { Authorization: `Bearer ${await getToken()}`, "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok || !res.body) throw toApiError(res.status, await res.json().catch(() => null));

  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    // Events are separated by a blank line.
    let end: number;
    while ((end = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      const name = block.match(/^event: (.+)$/m)?.[1];
      const data = block.match(/^data: (.+)$/m)?.[1];
      if (name && data) onEvent({ event: name, data: JSON.parse(data) } as ChatEvent);
    }
  }
}

export const listConversations = () => api<Conversation[]>("/conversations");

export const listMessages = (id: string) => api<StoredMessage[]>(`/conversations/${id}/messages`);

export const renameConversation = (id: string, title: string) =>
  api<{ id: string; title: string }>(`/conversations/${id}`, { method: "PATCH", json: { title } });

export const deleteConversation = (id: string) => api<void>(`/conversations/${id}`, { method: "DELETE" });

export const sendFeedback = (messageId: string, value: 1 | -1, comment?: string) =>
  api<void>(`/messages/${messageId}/feedback`, { method: "PATCH", json: { value, comment: comment || null } });
