"use client";

import { MessageSquarePlus, Send, Square, Trash2 } from "lucide-react";
import { type KeyboardEvent, useCallback, useEffect, useRef, useState } from "react";

import { ChatMessage, type UiMessage } from "@/components/chat/chat-message";
import { DocumentTextSheet, type SheetDocument } from "@/components/documents/document-text-sheet";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import {
  type ChatEvent,
  type Citation,
  type Conversation,
  type StoredMessage,
  deleteConversation,
  listConversations,
  listMessages,
  sendFeedback,
  streamChat,
} from "@/lib/chat";
import { ApiError } from "@/lib/documents";
import { createClient } from "@/lib/supabase/client";
import { cn } from "@/lib/utils";

type Team = { id: string; name: string };
const ALL_TEAMS = "__all__";

async function getToken(): Promise<string> {
  const { data } = await createClient().auth.getSession();
  if (!data.session) throw new ApiError("Your session expired. Please log in again.", 401);
  return data.session.access_token;
}

function fromStored(m: StoredMessage, question: string | null): UiMessage {
  return {
    key: m.id,
    id: m.id,
    role: m.role,
    content: m.content,
    status: m.status,
    stage: null,
    sources: [],
    citations: m.citations,
    related: m.related,
    model: m.model,
    cacheHit: m.cache_hit,
    uncited: m.uncited,
    feedback: m.feedback,
    error: m.status === "error" ? "답변을 만드는 중 오류가 발생했습니다." : null,
    question,
  };
}

function newMessage(role: UiMessage["role"], content: string, question: string | null = null): UiMessage {
  return {
    key: crypto.randomUUID(),
    id: null,
    role,
    content,
    status: role === "user" ? "complete" : "streaming",
    stage: role === "user" ? null : "searching",
    sources: [],
    citations: [],
    related: [],
    model: null,
    cacheHit: false,
    uncited: false,
    feedback: null,
    error: null,
    question,
  };
}

export function ChatView({ teams }: { teams: Team[] }) {
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [input, setInput] = useState("");
  const [teamId, setTeamId] = useState(ALL_TEAMS);
  const [streaming, setStreaming] = useState(false);
  const [listError, setListError] = useState<string | null>(null);
  const [opened, setOpened] = useState<{ document: SheetDocument; chunkId: string } | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  const refreshConversations = useCallback(async () => {
    try {
      setConversations(await listConversations(await getToken()));
      setListError(null);
    } catch (err) {
      setListError(err instanceof Error ? err.message : "Could not load conversations.");
    }
  }, []);

  useEffect(() => {
    // Initial load of the sidebar: an external fetch, then one state update.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void refreshConversations();
  }, [refreshConversations]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ block: "end" });
  }, [messages]);

  const update = (key: string, change: (m: UiMessage) => Partial<UiMessage>) =>
    setMessages((all) => all.map((m) => (m.key === key ? { ...m, ...change(m) } : m)));

  async function ask(question: string, history: UiMessage[] = messages) {
    if (!question.trim() || streaming) return;
    const user = newMessage("user", question);
    const answer = newMessage("assistant", "", question);
    setMessages([...history, user, answer]);
    setStreaming(true);
    const controller = new AbortController();
    abortRef.current = controller;

    const onEvent = (e: ChatEvent) => {
      switch (e.event) {
        case "meta":
          setConversationId(e.data.conversation_id);
          update(user.key, () => ({ id: e.data.user_message_id }));
          update(answer.key, () => ({ id: e.data.assistant_message_id }));
          if (e.data.new_conversation) {
            const now = new Date().toISOString();
            setConversations((all) => [
              { id: e.data.conversation_id, title: e.data.conversation_title, created_at: now, updated_at: now },
              ...all,
            ]);
          }
          break;
        case "status":
          update(answer.key, () => ({ stage: e.data.stage }));
          break;
        case "sources":
          update(answer.key, () => (e.data.kind === "related" ? { related: e.data.sources } : { sources: e.data.sources }));
          break;
        case "token":
          update(answer.key, (m) => ({ content: m.content + e.data.text }));
          break;
        case "citations":
          update(answer.key, () => ({ content: e.data.content, citations: e.data.citations, uncited: e.data.uncited }));
          break;
        case "done":
          update(answer.key, () => ({
            status: e.data.status,
            model: e.data.model,
            cacheHit: e.data.cache_hit,
            uncited: e.data.uncited,
            stage: null,
          }));
          break;
        case "error":
          update(answer.key, () => ({ status: "error", error: e.data.message, stage: null }));
          break;
      }
    };

    try {
      await streamChat(
        await getToken(),
        {
          message: question,
          conversation_id: conversationId ?? undefined,
          team_id: teamId === ALL_TEAMS ? undefined : teamId,
        },
        onEvent,
        controller.signal,
      );
    } catch (err) {
      if (controller.signal.aborted) {
        update(answer.key, () => ({ status: "stopped", stage: null }));
      } else {
        const message = err instanceof Error ? err.message : "Chat failed.";
        update(answer.key, () => ({ status: "error", error: message, stage: null }));
      }
    } finally {
      // A stream that ended without done/error (e.g. the server restarted) must not spin forever.
      update(answer.key, (m) => (m.status === "streaming" ? { status: "error", error: "연결이 끊어졌습니다.", stage: null } : {}));
      abortRef.current = null;
      setStreaming(false);
    }
  }

  function send() {
    const q = input.trim();
    if (!q) return;
    setInput("");
    void ask(q);
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    // Enter sends, Shift+Enter is a new line. isComposing: Korean IME is still building a syllable.
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      send();
    }
  }

  function retry(failed: UiMessage) {
    const index = messages.findIndex((m) => m.key === failed.key);
    // Drop the failed answer and its question, then ask again.
    void ask(failed.question ?? "", messages.slice(0, Math.max(0, index - 1)));
  }

  async function openConversation(id: string) {
    if (streaming) return;
    setConversationId(id);
    setMessages([]);
    try {
      const stored = await listMessages(await getToken(), id);
      let lastQuestion: string | null = null;
      setMessages(
        stored.map((m) => {
          if (m.role === "user") lastQuestion = m.content;
          return fromStored(m, m.role === "assistant" ? lastQuestion : null);
        }),
      );
    } catch (err) {
      setListError(err instanceof Error ? err.message : "Could not load the conversation.");
    }
  }

  function newChat() {
    if (streaming) return;
    setConversationId(null);
    setMessages([]);
  }

  async function removeConversation(id: string) {
    if (!window.confirm("이 대화를 삭제할까요? (Delete this conversation?)")) return;
    try {
      await deleteConversation(await getToken(), id);
      setConversations((all) => all.filter((c) => c.id !== id));
      if (id === conversationId) newChat();
    } catch (err) {
      setListError(err instanceof Error ? err.message : "Could not delete.");
    }
  }

  async function feedback(m: UiMessage, value: 1 | -1) {
    if (!m.id) return;
    update(m.key, () => ({ feedback: value }));
    try {
      await sendFeedback(await getToken(), m.id, value);
    } catch {
      update(m.key, () => ({ feedback: m.feedback }));
    }
  }

  const openCitation = (c: Citation) =>
    setOpened({ document: { id: c.document_id, title: c.document_title }, chunkId: c.chunk_id });

  return (
    <div className="grid min-h-0 flex-1 gap-4 md:grid-cols-[15rem_1fr]">
      <aside className="flex min-h-0 flex-col gap-2 md:border-r md:pr-4">
        <Button variant="outline" onClick={newChat} disabled={streaming}>
          <MessageSquarePlus />
          New chat
        </Button>
        {listError && <p className="text-xs text-destructive">{listError}</p>}
        <nav className="flex max-h-40 flex-col gap-0.5 overflow-y-auto md:max-h-none" aria-label="Conversations">
          {conversations.length === 0 && <p className="px-2 text-xs text-muted-foreground">No conversations yet.</p>}
          {conversations.map((c) => (
            <div
              key={c.id}
              className={cn(
                "group flex items-center gap-1 rounded-md pr-1 text-sm hover:bg-muted",
                c.id === conversationId && "bg-muted font-medium",
              )}
            >
              <button
                type="button"
                className="min-w-0 flex-1 truncate px-2 py-1.5 text-left"
                onClick={() => void openConversation(c.id)}
                disabled={streaming}
                title={c.title ?? ""}
              >
                {c.title ?? "Untitled"}
              </button>
              <Button
                size="icon-xs"
                variant="ghost"
                className="opacity-60 group-hover:opacity-100"
                aria-label={`Delete ${c.title ?? "conversation"}`}
                onClick={() => void removeConversation(c.id)}
                disabled={streaming}
              >
                <Trash2 />
              </Button>
            </div>
          ))}
        </nav>
      </aside>

      <section className="flex min-h-0 flex-col gap-3">
        <div className="flex min-h-[20rem] flex-1 flex-col gap-4 overflow-y-auto rounded-lg border p-4">
          {messages.length === 0 ? (
            <div className="m-auto max-w-sm text-center text-sm text-muted-foreground">
              <p className="mb-1 font-medium text-foreground">팀 문서에 질문하세요</p>
              <p>예: 연차는 며칠이에요? · 출장비는 어떻게 정산하나요? · How many sick days do I get?</p>
            </div>
          ) : (
            messages.map((m) => (
              <ChatMessage key={m.key} message={m} onOpen={openCitation} onFeedback={feedback} onRetry={retry} />
            ))
          )}
          <div ref={bottomRef} />
        </div>

        <div className="flex flex-col gap-2 rounded-lg border p-2 focus-within:ring-2 focus-within:ring-ring/50">
          <textarea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={onKeyDown}
            rows={2}
            maxLength={2000}
            placeholder="질문을 입력하세요 (Enter: 보내기, Shift+Enter: 줄바꿈)"
            aria-label="Message"
            className="w-full resize-none bg-transparent px-2 py-1 text-sm outline-none"
            autoFocus
          />
          <div className="flex items-center justify-between gap-2">
            <Select
              items={{ [ALL_TEAMS]: "All my teams", ...Object.fromEntries(teams.map((t) => [t.id, t.name])) }}
              value={teamId}
              onValueChange={(value) => value && setTeamId(value)}
            >
              <SelectTrigger size="sm" className="min-w-36" aria-label="Team">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ALL_TEAMS}>All my teams</SelectItem>
                {teams.map((t) => (
                  <SelectItem key={t.id} value={t.id}>
                    {t.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {streaming ? (
              <Button size="sm" variant="destructive" onClick={() => abortRef.current?.abort()}>
                <Square />
                Stop
              </Button>
            ) : (
              <Button size="sm" onClick={send} disabled={!input.trim()}>
                <Send />
                Send
              </Button>
            )}
          </div>
        </div>
      </section>

      <DocumentTextSheet
        document={opened?.document ?? null}
        focusChunkId={opened?.chunkId ?? null}
        getToken={getToken}
        onClose={() => setOpened(null)}
      />
    </div>
  );
}
