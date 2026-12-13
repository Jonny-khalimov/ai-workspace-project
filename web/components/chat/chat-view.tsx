"use client";

import { ArrowDown, FileText, MessagesSquare, Send, Sparkles, Square, X } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { type KeyboardEvent, useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import type { ApprovalState } from "@/components/chat/approval-card";
import { ChatMessage, type UiAgent, type UiMessage } from "@/components/chat/chat-message";
import { ConversationList } from "@/components/chat/conversation-list";
import { EmptyDocuments, useReadyCount } from "@/components/shell/empty-documents";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import {
  type ActionOut,
  type AgentInfo,
  type AgentStep,
  type Artifact,
  type CalendarPayload,
  type EmailPayload,
  approveAction,
  getAction,
  rejectAction,
} from "@/lib/agent";
import { ApiError, errorMessage } from "@/lib/api";
import {
  type ChatEvent,
  type Conversation,
  type StoredMessage,
  deleteConversation,
  listConversations,
  listMessages,
  renameConversation,
  sendFeedback,
  streamChat,
} from "@/lib/chat";
import { getDocument, getSuggestions } from "@/lib/documents";
import { useI18n } from "@/lib/i18n";
import { useWorkspace } from "@/lib/workspace";

function agentFromStored(info: AgentInfo | null): UiAgent | null {
  if (!info) return null;
  return {
    runId: info.run_id,
    steps: info.steps ?? [],
    artifacts: info.artifacts ?? [],
    approval: info.approval ?? null,
    // The real state is fetched from /agent/actions/{id} after loading.
    approvalState: info.approval ? { status: "pending" } : null,
    llmCalls: info.llm_calls ?? null,
  };
}

const emptyAgent = (runId: string | null): UiAgent => ({
  runId, steps: [], artifacts: [], approval: null, approvalState: null, llmCalls: null,
});

function artifactKey(a: Artifact): string {
  switch (a.kind) {
    case "report":
      return `report:${a.report_id}`;
    case "compare":
      return `compare:${a.doc_a.id}:${a.doc_b.id}`;
    case "summary":
      return `summary:${a.document_id}`;
    case "action":
      return `action:${a.action_id}:${a.status}`;
  }
}

function upsertStep(steps: AgentStep[], step: AgentStep): AgentStep[] {
  const i = steps.findIndex((s) => s.id === step.id);
  if (i === -1) return [...steps, step];
  return steps.map((s, j) => (j === i ? { ...s, ...step } : s));
}

const timeOf = (iso: string | null | undefined, locale: string) =>
  new Date(iso ?? Date.now()).toLocaleTimeString(locale === "ko" ? "ko-KR" : "en-US", { hour: "2-digit", minute: "2-digit" });

function stateFromAction(a: ActionOut, locale: string): ApprovalState {
  switch (a.status) {
    case "executed":
      return { status: "executed", time: timeOf(a.executed_at, locale), demo: a.result?.provider === "demo" };
    case "failed":
      return { status: "failed", error: a.error };
    case "rejected":
      return { status: "rejected" };
    case "expired":
      return { status: "expired" };
    case "approved": // approved but not executed (the stream was cut): nothing more to do here
      return { status: "failed", error: a.error };
    default:
      return { status: "pending" };
  }
}

/** A resumed run repeats the earlier steps/results in its state: show each one only once per run. */
function visibleParts(messages: UiMessage[]): Map<string, { steps: AgentStep[]; artifacts: Artifact[] }> {
  const seenSteps = new Set<string>();
  const seenArtifacts = new Set<string>();
  const out = new Map<string, { steps: AgentStep[]; artifacts: Artifact[] }>();
  for (const m of messages) {
    if (!m.agent) continue;
    const run = m.agent.runId ?? m.key;
    const steps = m.agent.steps.filter((s) => !seenSteps.has(`${run}:${s.id}`));
    const artifacts = m.agent.artifacts.filter((a) => !seenArtifacts.has(`${run}:${artifactKey(a)}`));
    steps.forEach((s) => seenSteps.add(`${run}:${s.id}`));
    artifacts.forEach((a) => seenArtifacts.add(`${run}:${artifactKey(a)}`));
    out.set(m.key, { steps, artifacts });
  }
  return out;
}

function fromStored(m: StoredMessage, question: string | null, errorText: string): UiMessage {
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
    error: m.status === "error" ? errorText : null,
    question,
    agent: agentFromStored(m.agent),
    answerLanguage: m.answer_language ?? null,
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
    agent: null,
    answerLanguage: null,
  };
}

const NEAR_BOTTOM_PX = 80;

export function ChatView() {
  const { t, locale } = useI18n();
  const { teamId, answerLanguage } = useWorkspace();
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const scopeId = searchParams.get("doc"); // "ask about this document"

  const [conversations, setConversations] = useState<Conversation[] | null>(null);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [loadingMessages, setLoadingMessages] = useState(false);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [listOpen, setListOpen] = useState(false);
  const [atBottom, setAtBottom] = useState(true);
  const [scope, setScope] = useState<{ id: string; title: string } | null>(null);
  const [suggestions, setSuggestions] = useState<{ teamId: string | null; questions: string[] } | null>(null);
  // Feature 2: also search my private documents ("Include my documents"). Off by default.
  const [includePrivate, setIncludePrivate] = useState(false);
  const readyCount = useReadyCount();
  const abortRef = useRef<AbortController | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);

  // --- loading ---------------------------------------------------------------------------

  useEffect(() => {
    listConversations()
      .then(setConversations)
      .catch((err: unknown) => {
        setConversations([]);
        toast.error(errorMessage(err, t("common.unknownError")));
      });
    // Load once; errors are shown in the user's language at that moment.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!scopeId) return;
    let stale = false;
    getDocument(scopeId)
      .then((d) => !stale && setScope({ id: d.id, title: d.title }))
      .catch(() => !stale && setScope(null));
    return () => {
      stale = true;
    };
  }, [scopeId]);
  const activeScope = scopeId && scope?.id === scopeId ? scope : null;

  // Suggested questions for an empty chat: heading titles of the team's documents (no LLM).
  // In the answer language ("auto" = the UI language, since that is how the user will ask).
  const suggestionLanguage = answerLanguage === "auto" ? locale : answerLanguage;
  useEffect(() => {
    let stale = false;
    getSuggestions(teamId, suggestionLanguage)
      .then((r) => !stale && setSuggestions({ teamId, questions: r.questions }))
      .catch(() => !stale && setSuggestions({ teamId, questions: [] }));
    return () => {
      stale = true;
    };
  }, [teamId, suggestionLanguage]);
  const suggested = suggestions?.teamId === teamId ? suggestions.questions : null;

  // --- auto-scroll -----------------------------------------------------------------------

  const scrollToBottom = useCallback((smooth = false) => {
    const el = scrollRef.current;
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: smooth ? "smooth" : "auto" });
  }, []);

  // Follow the stream only while the user is at the bottom; scrolling up stops following.
  useEffect(() => {
    if (atBottom) scrollToBottom();
  }, [messages, atBottom, scrollToBottom]);

  function onScroll() {
    const el = scrollRef.current;
    if (!el) return;
    setAtBottom(el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX);
  }

  // --- Esc stops streaming (from anywhere on the page) ------------------------------------

  useEffect(() => {
    if (!streaming) return;
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key === "Escape") abortRef.current?.abort();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [streaming]);

  // --- asking ----------------------------------------------------------------------------

  const update = (key: string, change: (m: UiMessage) => Partial<UiMessage>) =>
    setMessages((all) => all.map((m) => (m.key === key ? { ...m, ...change(m) } : m)));

  /** One SSE handler for /chat and the approval continuation (`userKey` is null there). */
  function handleEvents(answerKey: string, userKey: string | null) {
    const setAgent = (change: (a: UiAgent) => Partial<UiAgent>) =>
      update(answerKey, (m) => ({ agent: { ...(m.agent ?? emptyAgent(null)), ...change(m.agent ?? emptyAgent(null)) } }));
    return (e: ChatEvent) => {
      switch (e.event) {
        case "meta":
          setConversationId(e.data.conversation_id);
          if (userKey) update(userKey, () => ({ id: e.data.user_message_id }));
          update(answerKey, () => ({ id: e.data.assistant_message_id }));
          if (e.data.route === "agent") setAgent(() => ({ runId: e.data.run_id ?? null }));
          if (e.data.resumed) break;
          if (e.data.new_conversation) {
            const now = new Date().toISOString();
            setConversations((all) => [
              { id: e.data.conversation_id, title: e.data.conversation_title ?? null, created_at: now, updated_at: now },
              ...(all ?? []),
            ]);
          } else {
            // Move it to the top of "today".
            setConversations((all) => {
              const list = all ?? [];
              const current = list.find((c) => c.id === e.data.conversation_id);
              if (!current) return list;
              const moved = { ...current, updated_at: new Date().toISOString() };
              return [moved, ...list.filter((c) => c.id !== current.id)];
            });
          }
          break;
        case "status":
          update(answerKey, () => ({ stage: e.data.stage }));
          break;
        case "sources":
          update(answerKey, () => (e.data.kind === "related" ? { related: e.data.sources } : { sources: e.data.sources }));
          break;
        case "token":
          update(answerKey, (m) => ({ content: m.content + e.data.text }));
          break;
        case "citations":
          update(answerKey, () => ({ content: e.data.content, citations: e.data.citations, uncited: e.data.uncited }));
          break;
        case "done":
          update(answerKey, () => ({
            status: e.data.status,
            model: e.data.model,
            cacheHit: e.data.cache_hit,
            uncited: e.data.uncited,
            stage: null,
            answerLanguage: e.data.answer_language ?? null,
          }));
          if (e.data.agent) setAgent((a) => ({ llmCalls: e.data.agent?.llm_calls ?? a.llmCalls }));
          break;
        case "title": // CHAT_AUTO_TITLE: a short LLM-made title replaces the trimmed question
          setConversations((all) =>
            (all ?? []).map((c) => (c.id === e.data.conversation_id ? { ...c, title: e.data.title } : c)),
          );
          break;
        case "agent_step":
          update(answerKey, () => ({ stage: null }));
          setAgent((a) => ({ steps: upsertStep(a.steps, e.data) }));
          break;
        case "tool_result": {
          const { artifact, step_id, summary } = e.data;
          setAgent((a) => ({
            steps: a.steps.map((s) => (s.id === step_id && s.ok ? { ...s, summary } : s)),
            artifacts: artifact ? [...a.artifacts.filter((x) => artifactKey(x) !== artifactKey(artifact)), artifact] : a.artifacts,
          }));
          if (artifact?.kind === "action") {
            const state: ApprovalState =
              artifact.status === "executed"
                ? { status: "executed", time: timeOf(null, locale), demo: artifact.result?.provider === "demo" }
                : artifact.status === "failed"
                  ? { status: "failed", error: artifact.error }
                  : { status: artifact.status === "expired" ? "expired" : "rejected" };
            setApprovalState(artifact.action_id, state);
          }
          break;
        }
        case "approval_required":
          setAgent(() => ({ approval: e.data, approvalState: { status: "pending" } }));
          break;
        case "error":
          update(answerKey, () => ({ status: "error", error: e.data.message, stage: null }));
          break;
      }
    };
  }

  const setApprovalState = (actionId: string, state: ApprovalState) =>
    setMessages((all) =>
      all.map((m) => (m.agent?.approval?.action_id === actionId ? { ...m, agent: { ...m.agent, approvalState: state } } : m)),
    );

  const showFinalPayload = (actionId: string, payload: EmailPayload | CalendarPayload) =>
    setMessages((all) =>
      all.map((m) =>
        m.agent?.approval?.action_id === actionId
          ? { ...m, agent: { ...m.agent, approval: { ...m.agent.approval, payload, final: true } } }
          : m,
      ),
    );

  /** Approve (maybe edited) or reject a pending action; the rest of the run streams into a new answer. */
  async function decide(
    m: UiMessage,
    decision: "approve" | "reject",
    edited?: EmailPayload | CalendarPayload,
    acknowledgeRisk = false,
  ) {
    const approval = m.agent?.approval;
    if (!approval || streaming) return;
    const previous = m.agent?.approvalState ?? { status: "pending" as const };
    setApprovalState(approval.action_id, { status: "submitting" });
    const answer = newMessage("assistant", "");
    answer.stage = null;
    answer.agent = emptyAgent(approval.run_id);
    let added = false;
    const handler = handleEvents(answer.key, null);
    const onEvent = (e: ChatEvent) => {
      if (!added) {
        added = true; // the server accepted the decision: show the continuation
        setMessages((all) => [...all, answer]);
        setAtBottom(true);
      }
      handler(e);
    };
    setStreaming(true);
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      if (decision === "approve") await approveAction(approval.action_id, edited ?? null, onEvent, controller.signal, acknowledgeRisk);
      else await rejectAction(approval.action_id, onEvent, controller.signal);
      if (decision === "reject") setApprovalState(approval.action_id, { status: "rejected" });
    } catch (err) {
      if (!added) {
        // Refused before anything ran: blocked recipient (422), expired (410) or already handled (409).
        if (err instanceof ApiError && err.status === 410) setApprovalState(approval.action_id, { status: "expired" });
        else if (err instanceof ApiError && err.status === 409) {
          const fresh = await getAction(approval.action_id).catch(() => null);
          setApprovalState(approval.action_id, fresh ? stateFromAction(fresh, locale) : previous);
        } else setApprovalState(approval.action_id, previous);
        if (decision === "approve" && !(err instanceof ApiError && (err.status === 410 || err.status === 409))) throw err;
        if (decision === "reject" || (err instanceof ApiError && err.status !== 422)) {
          toast.error(errorMessage(err, t("common.unknownError")));
        }
      } else if (controller.signal.aborted) {
        update(answer.key, () => ({ status: "stopped", stage: null }));
      } else {
        update(answer.key, () => ({ status: "error", error: errorMessage(err, t("chat.errorGeneric")), stage: null }));
      }
    } finally {
      if (added) {
        update(answer.key, (x) => (x.status === "streaming" ? { status: "error", error: t("chat.disconnected"), stage: null } : {}));
        // If the stream ended without the action result, ask the server what happened.
        const fresh = await getAction(approval.action_id).catch(() => null);
        if (fresh && fresh.status !== "pending") {
          setMessages((all) =>
            all.map((x) =>
              x.agent?.approval?.action_id === approval.action_id && x.agent.approvalState?.status === "submitting"
                ? { ...x, agent: { ...x.agent, approvalState: stateFromAction(fresh, locale) } }
                : x,
            ),
          );
        }
      }
      abortRef.current = null;
      setStreaming(false);
    }
  }

  async function ask(question: string, history: UiMessage[] = messages, regenerate = false) {
    if (!question.trim() || streaming) return;
    const user = newMessage("user", question);
    const answer = newMessage("assistant", "", question);
    setMessages([...history, user, answer]);
    setStreaming(true);
    setAtBottom(true);
    const controller = new AbortController();
    abortRef.current = controller;

    const onEvent = handleEvents(answer.key, user.key);

    try {
      await streamChat(
        {
          message: question,
          conversation_id: conversationId ?? undefined,
          team_id: teamId ?? undefined,
          document_ids: activeScope ? [activeScope.id] : undefined,
          regenerate: regenerate || undefined,
          include_private: includePrivate || undefined,
        },
        onEvent,
        controller.signal,
      );
    } catch (err) {
      if (controller.signal.aborted) {
        update(answer.key, () => ({ status: "stopped", stage: null }));
      } else {
        update(answer.key, () => ({ status: "error", error: errorMessage(err, t("chat.errorGeneric")), stage: null }));
      }
    } finally {
      // A stream that ended without done/error (e.g. the server restarted) must not spin forever.
      update(answer.key, (m) => (m.status === "streaming" ? { status: "error", error: t("chat.disconnected"), stage: null } : {}));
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

  /** Drop the failed/old answer and its question, then ask again. */
  function askAgain(m: UiMessage, regenerate: boolean) {
    const index = messages.findIndex((x) => x.key === m.key);
    void ask(m.question ?? "", messages.slice(0, Math.max(0, index - 1)), regenerate);
  }

  // --- conversations ---------------------------------------------------------------------

  async function openConversation(id: string) {
    if (streaming) return;
    setListOpen(false);
    setConversationId(id);
    setMessages([]);
    setLoadingMessages(true);
    try {
      const stored = await listMessages(id);
      let lastQuestion: string | null = null;
      setMessages(
        stored.map((m) => {
          if (m.role === "user") lastQuestion = m.content;
          return fromStored(m, m.role === "assistant" ? lastQuestion : null, t("chat.errorGeneric"));
        }),
      );
      setAtBottom(true);
      for (const m of stored) {
        const actionId = m.agent?.approval?.action_id;
        if (actionId) {
          void getAction(actionId)
            .then((a) => {
              setApprovalState(actionId, stateFromAction(a, locale));
              // Show what was really sent (the user may have edited the proposal).
              if (a.final_payload) showFinalPayload(actionId, a.final_payload);
            })
            .catch(() => setApprovalState(actionId, { status: "expired" }));
        }
      }
    } catch (err) {
      toast.error(errorMessage(err, t("common.unknownError")));
    } finally {
      setLoadingMessages(false);
    }
  }

  function newChat() {
    if (streaming) return;
    setListOpen(false);
    setConversationId(null);
    setMessages([]);
    inputRef.current?.focus();
  }

  async function rename(id: string, title: string) {
    try {
      const saved = await renameConversation(id, title);
      setConversations((all) => (all ?? []).map((c) => (c.id === id ? { ...c, title: saved.title } : c)));
      toast.success(t("chat.renamed"));
    } catch (err) {
      toast.error(errorMessage(err, t("common.unknownError")));
    }
  }

  async function remove(id: string) {
    try {
      await deleteConversation(id);
      setConversations((all) => (all ?? []).filter((c) => c.id !== id));
      if (id === conversationId) newChat();
      toast.success(t("chat.deleted"));
    } catch (err) {
      toast.error(errorMessage(err, t("common.unknownError")));
      throw err;
    }
  }

  async function feedback(m: UiMessage, value: 1 | -1, comment?: string) {
    if (!m.id) return;
    update(m.key, () => ({ feedback: value }));
    try {
      await sendFeedback(m.id, value, comment);
      toast.success(t("chat.feedbackThanks"));
    } catch (err) {
      update(m.key, () => ({ feedback: m.feedback }));
      toast.error(errorMessage(err, t("common.unknownError")));
    }
  }

  function clearScope() {
    const next = new URLSearchParams(searchParams.toString());
    next.delete("doc");
    const qs = next.toString();
    router.replace(qs ? `${pathname}?${qs}` : pathname);
  }

  // --- render ----------------------------------------------------------------------------

  const lastAssistant = [...messages].reverse().find((m) => m.role === "assistant");
  const parts = visibleParts(messages);
  const noDocuments = readyCount === 0 && !scopeId;
  const list = (
    <ConversationList
      conversations={conversations}
      activeId={conversationId}
      disabled={streaming}
      onNew={newChat}
      onOpen={(id) => void openConversation(id)}
      onRename={rename}
      onDelete={remove}
    />
  );

  return (
    <div className="flex min-h-0 flex-1">
      <aside className="hidden w-64 shrink-0 flex-col border-r p-3 lg:flex">{list}</aside>
      <Sheet open={listOpen} onOpenChange={setListOpen}>
        <SheetContent side="left" className="w-72 gap-3 p-3 pt-12">
          <SheetTitle className="sr-only">{t("chat.conversations")}</SheetTitle>
          {list}
        </SheetContent>
      </Sheet>

      <section className="flex min-w-0 flex-1 flex-col">
        <div className="flex items-center gap-2 border-b px-3 py-2 sm:px-4">
          <Button
            variant="ghost"
            size="icon-sm"
            className="lg:hidden"
            onClick={() => setListOpen(true)}
            aria-label={t("chat.openConversations")}
          >
            <MessagesSquare />
          </Button>
          <h1 className="truncate text-sm font-medium">
            {conversations?.find((c) => c.id === conversationId)?.title || t("chat.newChat")}
          </h1>
          {scopeId && (
            <span className="ml-auto inline-flex max-w-[60%] items-center gap-1 rounded-full border bg-primary/5 py-0.5 pr-0.5 pl-2 text-xs">
              <FileText className="size-3 shrink-0 text-primary" />
              <span className="truncate" title={t("chat.scopedTo")}>
                {activeScope?.title ?? "…"}
              </span>
              <Button
                size="icon-xs"
                variant="ghost"
                className="size-5 rounded-full"
                onClick={clearScope}
                aria-label={t("chat.removeScope")}
                disabled={streaming}
              >
                <X className="size-3" />
              </Button>
            </span>
          )}
        </div>

        <div className="relative flex min-h-0 flex-1 flex-col">
          <div
            ref={scrollRef}
            onScroll={onScroll}
            className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-3 py-4 sm:px-6"
            aria-live="polite"
          >
            <div className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-4">
              {loadingMessages ? (
                <div className="flex flex-col gap-4">
                  <Skeleton className="ml-auto h-9 w-1/2 rounded-2xl" />
                  <Skeleton className="h-24 w-4/5 rounded-2xl" />
                </div>
              ) : messages.length === 0 ? (
                noDocuments ? (
                  <EmptyDocuments />
                ) : (
                  <EmptyChat suggestions={suggested} onPick={(q) => void ask(q)} />
                )
              ) : (
                messages.map((m) => (
                  <ChatMessage
                    key={m.key}
                    message={m}
                    canRegenerate={!streaming && m.key === lastAssistant?.key && conversationId !== null}
                    onFeedback={(msg, v, c) => void feedback(msg, v, c)}
                    onRetry={(msg) => askAgain(msg, false)}
                    onRegenerate={(msg) => askAgain(msg, true)}
                    visibleSteps={parts.get(m.key)?.steps}
                    visibleArtifacts={parts.get(m.key)?.artifacts}
                    onApprove={(msg, edited, ack) => decide(msg, "approve", edited, ack)}
                    onReject={(msg) => void decide(msg, "reject")}
                  />
                ))
              )}
            </div>
          </div>
          {!atBottom && messages.length > 0 && (
            <Button
              size="sm"
              variant="secondary"
              className="absolute bottom-3 left-1/2 -translate-x-1/2 rounded-full shadow-md"
              onClick={() => {
                setAtBottom(true);
                scrollToBottom(true);
              }}
            >
              <ArrowDown />
              {t("chat.scrollToLatest")}
            </Button>
          )}
        </div>

        <div className="border-t p-3 sm:px-6">
          <div className="mx-auto flex max-w-3xl flex-col gap-2 rounded-xl border p-2 focus-within:ring-2 focus-within:ring-ring/50">
            <textarea
              ref={inputRef}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={onKeyDown}
              rows={2}
              maxLength={2000}
              placeholder={t("chat.placeholder")}
              data-testid="chat-input"
              aria-label={t("chat.messageLabel")}
              className="w-full resize-none bg-transparent px-2 py-1 text-sm outline-none disabled:opacity-60"
              disabled={noDocuments}
              autoFocus
            />
            <div className="flex items-center justify-end gap-2">
              <label className="mr-auto flex cursor-pointer items-center gap-1.5 px-1 text-xs text-muted-foreground select-none">
                <Checkbox
                  checked={includePrivate}
                  onCheckedChange={(v) => setIncludePrivate(v === true)}
                  disabled={streaming}
                  data-testid="include-private"
                />
                {t("chat.includePrivate")}
              </label>
              {streaming ? (
                <Button size="sm" variant="destructive" onClick={() => abortRef.current?.abort()} aria-keyshortcuts="Escape">
                  <Square />
                  {t("chat.stop")}
                </Button>
              ) : (
                <Button size="sm" onClick={send} disabled={!input.trim() || noDocuments} data-testid="chat-send">
                  <Send />
                  {t("chat.send")}
                </Button>
              )}
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}

function EmptyChat({ suggestions, onPick }: { suggestions: string[] | null; onPick: (q: string) => void }) {
  const { t } = useI18n();
  return (
    <div className="m-auto flex w-full max-w-lg flex-col items-center gap-4 text-center" data-testid="empty-chat">
      <span className="flex size-12 items-center justify-center rounded-full bg-primary/10 text-primary">
        <Sparkles className="size-6" />
      </span>
      <div>
        <p className="font-semibold">{t("chat.emptyTitle")}</p>
        <p className="mt-1 text-sm text-muted-foreground">
          {suggestions?.length ? t("chat.emptyHint") : t("chat.emptyFallback")}
        </p>
      </div>
      {suggestions === null ? (
        <div className="grid w-full gap-2 sm:grid-cols-2">
          {[0, 1].map((i) => (
            <Skeleton key={i} className="h-12" />
          ))}
        </div>
      ) : (
        suggestions.length > 0 && (
          <div className="grid w-full gap-2 sm:grid-cols-2">
            {suggestions.map((q) => (
              <button
                key={q}
                type="button"
                onClick={() => onPick(q)}
                className="rounded-lg border bg-card px-3 py-2.5 text-left text-sm transition-colors hover:border-primary/50 hover:bg-muted"
              >
                {q}
              </button>
            ))}
          </div>
        )
      )}
    </div>
  );
}
