"use client";

import { Database, Loader2, RotateCcw, ThumbsDown, ThumbsUp, TriangleAlert } from "lucide-react";
import { useState } from "react";

import { AnswerMarkdown } from "@/components/chat/answer-markdown";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { Citation, MessageStatus } from "@/lib/chat";
import { pageLabel } from "@/lib/search";
import { cn } from "@/lib/utils";

export type UiMessage = {
  key: string; // local key (server ids arrive with the `meta` event)
  id: string | null;
  role: "user" | "assistant";
  content: string;
  status: "streaming" | MessageStatus;
  stage: "searching" | "generating" | null;
  sources: Citation[]; // numbered sources sent to the model (chips while streaming)
  citations: Citation[]; // final, renumbered citations (after the `citations` event)
  related: Citation[]; // "not found": closest passages, not citations
  model: string | null;
  cacheHit: boolean;
  uncited: boolean;
  feedback: 1 | -1 | null;
  error: string | null;
  question: string | null; // for Retry
};

type Props = {
  message: UiMessage;
  onOpen: (c: Citation) => void;
  onFeedback: (message: UiMessage, value: 1 | -1) => void;
  onRetry: (message: UiMessage) => void;
};

const STAGE_LABEL = { searching: "문서 검색 중…", generating: "답변 작성 중…" } as const;

export function ChatMessage({ message, onOpen, onFeedback, onRetry }: Props) {
  if (message.role === "user") {
    return (
      <div className="flex justify-end">
        <p className="max-w-[85%] rounded-2xl rounded-br-sm bg-primary px-4 py-2 text-sm whitespace-pre-wrap text-primary-foreground">
          {message.content}
        </p>
      </div>
    );
  }
  return <AssistantMessage message={message} onOpen={onOpen} onFeedback={onFeedback} onRetry={onRetry} />;
}

function AssistantMessage({ message: m, onOpen, onFeedback, onRetry }: Props) {
  const [showRelated, setShowRelated] = useState(false);
  // While streaming the model's numbers point at `sources`; afterwards at the renumbered `citations`.
  const lookup = m.citations.length > 0 || m.status !== "streaming" ? m.citations : m.sources;
  const byNumber = new Map(lookup.map((c) => [c.n, c]));
  const waiting = m.status === "streaming" && !m.content;

  return (
    <div className="flex max-w-[95%] flex-col gap-2">
      {waiting && m.stage && (
        <p className="flex items-center gap-2 text-sm text-muted-foreground" aria-live="polite">
          <Loader2 className="size-4 animate-spin" />
          {STAGE_LABEL[m.stage]}
        </p>
      )}

      {m.content && (
        <div className={cn("rounded-2xl rounded-bl-sm border bg-card px-4 py-3", m.status === "not_found" && "border-dashed")}>
          <AnswerMarkdown
            text={m.content}
            isCitation={(n) => byNumber.has(n)}
            onCite={(n) => {
              const c = byNumber.get(n);
              if (c) onOpen(c);
            }}
          />
          {m.status === "streaming" && <span className="ml-0.5 inline-block h-4 w-1.5 animate-pulse bg-foreground/60 align-middle" />}
        </div>
      )}

      {m.status === "error" && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg bg-destructive/10 p-3 text-sm text-destructive">
          <TriangleAlert className="size-4 shrink-0" />
          <span className="flex-1">{m.error ?? "문제가 발생했습니다."}</span>
          {m.question && (
            <Button size="sm" variant="outline" onClick={() => onRetry(m)}>
              <RotateCcw />
              다시 시도
            </Button>
          )}
        </div>
      )}

      {m.status === "stopped" && <p className="text-xs text-muted-foreground">답변을 중지했습니다.</p>}

      {m.citations.length > 0 && (
        <ol className="flex flex-col gap-1 text-xs">
          {m.citations.map((c) => (
            <li key={`${c.n}-${c.chunk_id}`}>
              <button
                type="button"
                onClick={() => onOpen(c)}
                className="flex w-full gap-2 rounded-md px-2 py-1 text-left hover:bg-muted"
                title={c.snippet}
              >
                <span className="font-semibold text-primary">[{c.n}]</span>
                <SourceLabel c={c} />
              </button>
            </li>
          ))}
        </ol>
      )}

      {m.status === "not_found" && m.related.length > 0 && (
        <div className="flex flex-col gap-1 text-xs">
          <button type="button" className="w-fit text-muted-foreground underline" onClick={() => setShowRelated((v) => !v)}>
            {showRelated ? "관련 구절 숨기기" : `관련 구절 보기 (${m.related.length})`}
          </button>
          {showRelated &&
            m.related.map((c) => (
              <button
                key={c.chunk_id}
                type="button"
                onClick={() => onOpen(c)}
                className="flex flex-col gap-0.5 rounded-md border border-dashed px-2 py-1.5 text-left opacity-80 hover:bg-muted"
              >
                <SourceLabel c={c} />
                <span className="text-muted-foreground">{c.snippet}</span>
              </button>
            ))}
        </div>
      )}

      {m.status !== "streaming" && m.status !== "error" && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          {m.cacheHit && (
            <Badge variant="secondary" className="gap-1">
              <Database className="size-3" />
              cached
            </Badge>
          )}
          {m.uncited && m.status === "complete" && <Badge variant="outline">출처 없음 (uncited)</Badge>}
          {m.model && <span>{m.model}</span>}
          {m.id && m.status !== "stopped" && (
            <span className="ml-auto flex gap-1">
              <FeedbackButton active={m.feedback === 1} label="Helpful" onClick={() => onFeedback(m, 1)}>
                <ThumbsUp />
              </FeedbackButton>
              <FeedbackButton active={m.feedback === -1} label="Not helpful" onClick={() => onFeedback(m, -1)}>
                <ThumbsDown />
              </FeedbackButton>
            </span>
          )}
        </div>
      )}
    </div>
  );
}

function SourceLabel({ c }: { c: Citation }) {
  const path = c.heading_path.filter((h) => h !== c.document_title).join(" › ");
  const pages = pageLabel(c.page_start, c.page_end);
  return (
    <span className="min-w-0">
      <span className="font-medium">{c.document_title}</span>
      {path && <span className="text-muted-foreground"> · {path}</span>}
      {pages && <span className="text-muted-foreground"> · {pages}</span>}
    </span>
  );
}

function FeedbackButton({ active, label, onClick, children }: { active: boolean; label: string; onClick: () => void; children: React.ReactNode }) {
  return (
    <Button
      size="icon-xs"
      variant={active ? "secondary" : "ghost"}
      aria-label={label}
      aria-pressed={active}
      onClick={onClick}
      className={cn(active && "text-primary")}
    >
      {children}
    </Button>
  );
}
