/**
 * Typed calls to the FastAPI chat endpoints, and a small reader for the POST /chat
 * Server-Sent Events stream. EventSource cannot POST or send an Authorization header,
 * so we read the fetch() body ourselves and split it into events.
 */

import { ApiError } from "@/lib/documents";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type Citation = {
  n: number;
  chunk_id: string;
  document_id: string;
  document_title: string;
  heading_path: string[];
  page_start: number | null;
  page_end: number | null;
  snippet: string;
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
  created_at: string;
};

export type ChatEvent =
  | {
      event: "meta";
      data: {
        conversation_id: string;
        conversation_title: string;
        new_conversation: boolean;
        user_message_id: string;
        assistant_message_id: string;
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
        cost_usd: number | null;
        latency_ms: number;
        timings_ms: Record<string, number>;
      };
    }
  | { event: "error"; data: { message: string; retryable: boolean } };

export type ChatRequest = { message: string; conversation_id?: string; team_id?: string };

async function errorFrom(res: Response, fallback: string): Promise<ApiError> {
  const detail = ((await res.json().catch(() => null)) as { detail?: unknown } | null)?.detail;
  return new ApiError(typeof detail === "string" ? detail : `${fallback} (HTTP ${res.status})`, res.status);
}

/** Calls onEvent for every SSE event until the stream ends. Abort `signal` to stop (the server saves a partial answer). */
export async function streamChat(
  token: string,
  body: ChatRequest,
  onEvent: (event: ChatEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  const res = await fetch(`${API_URL}/chat`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok || !res.body) throw await errorFrom(res, "Chat failed");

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

async function request<T>(token: string, path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", ...init.headers },
    cache: "no-store",
  });
  if (!res.ok) throw await errorFrom(res, "Request failed");
  return (res.status === 204 ? undefined : await res.json()) as T;
}

export const listConversations = (token: string) => request<Conversation[]>(token, "/conversations");

export const listMessages = (token: string, id: string) =>
  request<StoredMessage[]>(token, `/conversations/${id}/messages`);

export const deleteConversation = (token: string, id: string) =>
  request<void>(token, `/conversations/${id}`, { method: "DELETE" });

export const sendFeedback = (token: string, messageId: string, value: 1 | -1) =>
  request<void>(token, `/messages/${messageId}/feedback`, { method: "PATCH", body: JSON.stringify({ value }) });
