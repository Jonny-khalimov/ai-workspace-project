"use client";

import { Copy, Database, Loader2, RefreshCw, RotateCcw, ThumbsDown, ThumbsUp, TriangleAlert } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { CompareCard, ReportCard } from "@/components/chat/agent-results";
import { AgentSteps } from "@/components/chat/agent-steps";
import { AnswerMarkdown } from "@/components/chat/answer-markdown";
import { ApprovalCard, type ApprovalState } from "@/components/chat/approval-card";
import { CitationChip, citationHref, headingTrail } from "@/components/chat/citation-chip";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import type { AgentStep, Approval, Artifact, CalendarPayload, EmailPayload } from "@/lib/agent";
import type { Citation, MessageStatus } from "@/lib/chat";
import { type Translate, useI18n } from "@/lib/i18n";
import { meetingLabel } from "@/lib/meetings";
import { pageLabel } from "@/lib/search";
import { cn } from "@/lib/utils";
import { useWorkspace } from "@/lib/workspace";

/** Step 10: what an agent run adds to an answer. */
export type UiAgent = {
  runId: string | null;
  steps: AgentStep[];
  artifacts: Artifact[];
  approval: Approval | null;
  approvalState: ApprovalState | null;
  llmCalls: number | null;
};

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
  question: string | null; // for Retry / Regenerate
  agent: UiAgent | null; // only for answers from the agent route
  answerLanguage: "ko" | "en" | null; // Feature 2: English answers show translated citation snippets
};

type Props = {
  message: UiMessage;
  /** Only the last answer can be regenerated (it replaces that answer). */
  canRegenerate: boolean;
  onFeedback: (message: UiMessage, value: 1 | -1, comment?: string) => void;
  onRetry: (message: UiMessage) => void;
  onRegenerate: (message: UiMessage) => void;
  /** Agent answers: steps / results not already shown by an earlier message of the same run. */
  visibleSteps?: AgentStep[];
  visibleArtifacts?: Artifact[];
  onApprove?: (message: UiMessage, edited: EmailPayload | CalendarPayload, acknowledgeRisk: boolean) => Promise<void>;
  onReject?: (message: UiMessage) => void;
};

/** The answer as plain text with its sources, for the clipboard. */
export function plainText(m: UiMessage, t: Translate): string {
  const body = m.content
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/^#{1,4}\s+/gm, "")
    .trim();
  if (m.citations.length === 0) return body;
  const lines = m.citations.map((c) => {
    const parts = [c.meeting ? meetingLabel(c.meeting, t) : c.document_title, ...headingTrail(c)].join(" › ");
    const pages = pageLabel(c.page_start, c.page_end);
    return `[${c.n}] ${parts}${pages ? ` · ${pages}` : ""}`;
  });
  return `${body}\n\n${t("chat.copySources")}:\n${lines.join("\n")}`;
}

export function ChatMessage(props: Props) {
  if (props.message.role === "user") {
    return (
      <div className="flex justify-end" data-testid="user-message">
        <p className="max-w-[85%] rounded-2xl rounded-br-sm bg-primary px-4 py-2 text-sm whitespace-pre-wrap text-primary-foreground">
          {props.message.content}
        </p>
      </div>
    );
  }
  return <AssistantMessage {...props} />;
}

function AssistantMessage(props: Props) {
  const { message: m, canRegenerate, onFeedback, onRetry, onRegenerate } = props;
  const { t } = useI18n();
  const { withTeam } = useWorkspace();
  const [showRelated, setShowRelated] = useState(false);
  // While streaming the model's numbers point at `sources`; afterwards at the renumbered `citations`.
  const lookup = m.citations.length > 0 || m.status !== "streaming" ? m.citations : m.sources;
  const byNumber = new Map(lookup.map((c) => [c.n, c]));
  const waiting = m.status === "streaming" && !m.content && !m.agent?.steps.length;
  const agent = m.agent;
  const steps = props.visibleSteps ?? agent?.steps ?? [];
  const artifacts = props.visibleArtifacts ?? agent?.artifacts ?? [];
  const finished = m.status !== "streaming" && m.status !== "error";

  async function copy() {
    try {
      await navigator.clipboard.writeText(plainText(m, t));
      toast.success(t("common.copied"));
    } catch {
      toast.error(t("common.unknownError"));
    }
  }

  return (
    <div className="flex max-w-[95%] flex-col gap-2" data-testid="assistant-message" data-status={m.status}>
      {waiting && m.stage && (
        <p className="flex items-center gap-2 text-sm text-muted-foreground" aria-live="polite">
          <Loader2 className="size-4 animate-spin" />
          {m.stage === "searching" ? t("chat.searching") : t("chat.generating")}
        </p>
      )}

      {agent && <AgentSteps steps={steps} running={m.status === "streaming"} llmCalls={agent.llmCalls ?? undefined} />}

      {m.content && (
        <div className={cn("rounded-2xl rounded-bl-sm border bg-card px-4 py-3", m.status === "not_found" && "border-dashed")}>
          <AnswerMarkdown
            text={m.content}
            renderCitation={(n, key) => {
              const c = byNumber.get(n);
              return c ? <CitationChip key={key} citation={c} translate={m.answerLanguage === "en"} /> : null;
            }}
          />
          {m.status === "streaming" && <span className="ml-0.5 inline-block h-4 w-1.5 animate-pulse bg-foreground/60 align-middle" />}
        </div>
      )}

      {artifacts.map((a) =>
        a.kind === "report" ? (
          <ReportCard key={`report-${a.report_id}`} report={a} />
        ) : a.kind === "compare" ? (
          <CompareCard key={`compare-${a.doc_a.id}-${a.doc_b.id}`} compare={a} />
        ) : null,
      )}

      {agent?.approval && agent.approvalState && props.onApprove && props.onReject && (
        <ApprovalCard
          key={`${agent.approval.action_id}${agent.approval.final ? "-final" : ""}`}
          approval={agent.approval}
          state={agent.approvalState}
          onApprove={(edited, acknowledgeRisk) => props.onApprove!(m, edited, acknowledgeRisk)}
          onReject={() => props.onReject!(m)}
        />
      )}

      {m.status === "error" && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg bg-destructive/10 p-3 text-sm text-destructive" role="alert">
          <TriangleAlert className="size-4 shrink-0" />
          <span className="flex-1">{m.error ?? t("chat.errorGeneric")}</span>
          {m.question && (
            <Button size="sm" variant="outline" onClick={() => onRetry(m)}>
              <RotateCcw />
              {t("common.retry")}
            </Button>
          )}
        </div>
      )}

      {m.status === "stopped" && <p className="text-xs text-muted-foreground">{t("chat.stopped")}</p>}

      {m.citations.length > 0 && (
        <ol className="flex flex-col gap-0.5 text-xs" aria-label={t("chat.sources")}>
          {m.citations.map((c) => (
            <li key={`${c.n}-${c.chunk_id}`}>
              <Link
                href={withTeam(citationHref(c))}
                prefetch={false}
                className="flex w-full gap-2 rounded-md px-2 py-1 text-left hover:bg-muted"
                title={c.snippet}
              >
                <span className="font-semibold text-primary">[{c.n}]</span>
                <SourceLabel c={c} />
              </Link>
            </li>
          ))}
        </ol>
      )}

      {m.status === "not_found" && m.related.length > 0 && (
        <div className="flex flex-col gap-1 text-xs">
          <button type="button" className="w-fit text-muted-foreground underline" onClick={() => setShowRelated((v) => !v)}>
            {showRelated ? t("chat.hideRelated") : t("chat.showRelated", { n: m.related.length })}
          </button>
          {showRelated &&
            m.related.map((c) => (
              <Link
                key={c.chunk_id}
                href={withTeam(citationHref(c))}
                prefetch={false}
                className="flex flex-col gap-0.5 rounded-md border border-dashed px-2 py-1.5 text-left opacity-80 hover:bg-muted"
              >
                <SourceLabel c={c} />
                <span className="text-muted-foreground">{c.snippet}</span>
              </Link>
            ))}
        </div>
      )}

      {finished && (
        <div className="flex flex-wrap items-center gap-1 text-xs text-muted-foreground">
          {m.cacheHit && (
            <Badge variant="secondary" className="gap-1">
              <Database className="size-3" />
              {t("chat.cached")}
            </Badge>
          )}
          {m.uncited && m.status === "complete" && <Badge variant="outline">{t("chat.uncited")}</Badge>}
          {m.model && <span className="mr-1">{m.model}</span>}
          <span className="ml-auto flex items-center gap-0.5">
            <IconAction label={t("chat.copyAnswer")} onClick={() => void copy()}>
              <Copy />
            </IconAction>
            {canRegenerate && m.question && (
              <IconAction label={t("chat.regenerate")} onClick={() => onRegenerate(m)}>
                <RefreshCw />
              </IconAction>
            )}
            {m.id && m.status !== "stopped" && (
              <>
                <IconAction label={t("chat.helpful")} active={m.feedback === 1} onClick={() => onFeedback(m, 1)}>
                  <ThumbsUp />
                </IconAction>
                <DislikeButton active={m.feedback === -1} onSend={(comment) => onFeedback(m, -1, comment)} />
              </>
            )}
          </span>
        </div>
      )}
    </div>
  );
}

function SourceLabel({ c }: { c: Citation }) {
  const { t } = useI18n();
  const path = headingTrail(c).join(" › ");
  const pages = pageLabel(c.page_start, c.page_end);
  return (
    <span className="min-w-0">
      <span className="font-medium">{c.meeting ? meetingLabel(c.meeting, t) : c.document_title}</span>
      {path && <span className="text-muted-foreground"> · {path}</span>}
      {pages && <span className="text-muted-foreground"> · {pages}</span>}
    </span>
  );
}

function IconAction({
  label,
  onClick,
  active = false,
  children,
}: {
  label: string;
  onClick: () => void;
  active?: boolean;
  children: React.ReactNode;
}) {
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <Button
            size="icon-xs"
            variant={active ? "secondary" : "ghost"}
            aria-label={label}
            aria-pressed={active || undefined}
            onClick={onClick}
            className={cn(active && "text-primary")}
          />
        }
      >
        {children}
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
}

/** 👎 asks for an optional comment before sending. */
function DislikeButton({ active, onSend }: { active: boolean; onSend: (comment: string) => void }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const [comment, setComment] = useState("");
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        render={
          <Button
            size="icon-xs"
            variant={active ? "secondary" : "ghost"}
            aria-label={t("chat.notHelpful")}
            aria-pressed={active || undefined}
            className={cn(active && "text-primary")}
          />
        }
      >
        <ThumbsDown />
      </PopoverTrigger>
      <PopoverContent align="end" className="w-72">
        <form
          className="flex flex-col gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            onSend(comment.trim());
            setOpen(false);
            setComment("");
          }}
        >
          <label htmlFor="feedback-comment" className="text-sm font-medium">
            {t("chat.feedbackTitle")}
          </label>
          <textarea
            id="feedback-comment"
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            maxLength={1000}
            rows={3}
            placeholder={t("chat.feedbackPlaceholder")}
            className="w-full resize-none rounded-md border bg-transparent px-2 py-1.5 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
          />
          <Button type="submit" size="sm" className="self-end">
            {t("chat.feedbackSend")}
          </Button>
        </form>
      </PopoverContent>
    </Popover>
  );
}
