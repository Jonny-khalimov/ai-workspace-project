"use client";

import { Check, ChevronDown, ChevronRight, Loader2, X } from "lucide-react";
import { useState } from "react";

import type { AgentStep } from "@/lib/agent";
import { useI18n } from "@/lib/i18n";
import { cn } from "@/lib/utils";

function seconds(ms: number): string {
  return ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`;
}

/** The collapsible "작업 단계" timeline under an agent answer: each tool step, duration, ✓/✗. */
export function AgentSteps({ steps, running, llmCalls }: { steps: AgentStep[]; running: boolean; llmCalls?: number }) {
  const { t } = useI18n();
  const [open, setOpen] = useState<boolean | null>(null);
  if (steps.length === 0) return null;
  const expanded = open ?? running; // open while working, collapsed afterwards (unless toggled)

  return (
    <div className="rounded-lg border bg-muted/30 text-xs">
      <button
        type="button"
        onClick={() => setOpen(!expanded)}
        className="flex w-full items-center gap-1.5 px-3 py-2 text-left font-medium text-muted-foreground hover:text-foreground"
        aria-expanded={expanded}
      >
        {expanded ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
        {t("agent.stepsCount", { n: steps.length })}
        {running && <Loader2 className="size-3.5 animate-spin" />}
        {!running && llmCalls ? <span className="ml-auto font-normal">{t("agent.llmCalls", { n: llmCalls })}</span> : null}
      </button>
      {expanded && (
        <ol className="flex flex-col gap-1 border-t px-3 py-2">
          {steps.map((s) => {
            const state = s.status ?? (s.ok ? "ok" : "error");
            return (
              <li key={s.id} className="flex items-start gap-2">
                <span
                  className={cn(
                    "mt-0.5 flex size-4 shrink-0 items-center justify-center rounded-full",
                    state === "ok" && "bg-success-subtle text-success-foreground",
                    state === "error" && "bg-destructive/15 text-destructive",
                    state === "running" && "text-muted-foreground",
                  )}
                  aria-label={state}
                >
                  {state === "running" ? (
                    <Loader2 className="size-3 animate-spin" />
                  ) : state === "ok" ? (
                    <Check className="size-3" />
                  ) : (
                    <X className="size-3" />
                  )}
                </span>
                <span className="min-w-0 flex-1">
                  <span className="text-foreground">{s.label}</span>
                  <span className="ml-1.5 font-mono text-2xs text-muted-foreground">{s.tool}</span>
                  {(s.summary || s.error) && (
                    <span className={cn("block", s.error ? "text-destructive" : "text-muted-foreground")}>
                      {s.error ?? s.summary}
                    </span>
                  )}
                </span>
                {state !== "running" && <span className="shrink-0 tabular-nums text-muted-foreground">{seconds(s.duration_ms)}</span>}
              </li>
            );
          })}
        </ol>
      )}
    </div>
  );
}
