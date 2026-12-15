"use client";

import { ChevronRight, Sparkles } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";

import { Badge } from "@/components/ui/badge";
import { useI18n } from "@/lib/i18n";
import { meetingHref, meetingLabel } from "@/lib/meetings";
import { pageLabel, type SearchResult } from "@/lib/search";
import { cn } from "@/lib/utils";
import { useWorkspace } from "@/lib/workspace";

type Props = {
  result: SearchResult;
  rank: number;
  debug: boolean;
};

/** Opens the meeting at that moment, or the document page: PDF preview at the page, or the Chunks tab at this chunk. */
function resultHref(r: SearchResult): string {
  if (r.meeting) return meetingHref(r.meeting);
  const params = new URLSearchParams({ chunk: r.chunk_id });
  if (r.page_start != null) params.set("page", String(r.page_start));
  return `/workspace/documents/${r.document_id}?${params}`;
}

export function ResultCard({ result, rank, debug }: Props) {
  const { t } = useI18n();
  const { withTeam } = useWorkspace();
  const pages = result.meeting ? meetingLabel(result.meeting, t) : pageLabel(result.page_start, result.page_end);
  const { scores } = result;

  return (
    <article className="rounded-xl border bg-card transition-colors hover:border-primary/50">
      <Link
        href={withTeam(resultHref(result))}
        prefetch={false}
        className="flex w-full flex-col gap-2 p-4 text-left focus-visible:outline-2 focus-visible:outline-ring"
        aria-label={t("search.open", { title: `${result.document_title}, ${result.heading_path.at(-1) ?? ""}` })}
      >
        <header className="flex flex-wrap items-center gap-2">
          <span className="font-mono text-xs text-muted-foreground">#{rank}</span>
          <span className="font-semibold">{result.document_title}</span>
          {pages && <Badge variant="outline">{pages}</Badge>}
          {result.chunk_type === "table" && <Badge>{t("search.table")}</Badge>}
          {scores.rerank != null && <RerankBar score={scores.rerank} />}
        </header>

        {result.heading_path.length > 1 && (
          <nav aria-label="Heading path" className="flex flex-wrap items-center gap-0.5 text-xs text-muted-foreground">
            {result.heading_path.slice(1).map((title, i, all) => (
              <span key={i} className="flex items-center gap-0.5">
                {i > 0 && <ChevronRight className="size-3" />}
                <span className={cn(i === all.length - 1 && "font-medium text-foreground")}>{title}</span>
              </span>
            ))}
          </nav>
        )}

        <p className="line-clamp-5 text-sm leading-relaxed whitespace-pre-wrap">
          {highlight(result.content, result.matched_terms)}
        </p>

        {scores.rerank_reason && (
          <p className="flex items-start gap-1.5 text-xs text-muted-foreground">
            <Sparkles className="mt-0.5 size-3 shrink-0" aria-hidden />
            {scores.rerank_reason}
          </p>
        )}

        {debug && <ScoreRow result={result} />}
      </Link>
    </article>
  );
}

/** Rerank score 0-10 as a small bar. */
export function RerankBar({ score }: { score: number }) {
  const tone = score >= 7 ? "bg-emerald-500" : score >= 4 ? "bg-amber-500" : "bg-muted-foreground/40";
  return (
    <span className="ml-auto flex items-center gap-1.5 text-xs tabular-nums text-muted-foreground" title="Rerank score (0-10)">
      <span className="h-1.5 w-16 overflow-hidden rounded-full bg-muted" aria-hidden>
        <span className={cn("block h-full rounded-full", tone)} style={{ width: `${score * 10}%` }} />
      </span>
      {score.toFixed(1)}/10
    </span>
  );
}

export function ScoreRow({ result }: { result: SearchResult }) {
  const s = result.scores;
  const item = (label: string, value: ReactNode) => (
    <span className="rounded bg-muted px-1.5 py-0.5">
      <span className="text-muted-foreground">{label}</span> {value}
    </span>
  );
  return (
    <div className="flex flex-wrap gap-1.5 font-mono text-[11px]">
      {item("keyword", s.keyword_rank != null ? `#${s.keyword_rank} (${s.keyword_score})` : "–")}
      {item("vector", s.vector_rank != null ? `#${s.vector_rank} (sim ${s.vector_similarity})` : "–")}
      {item("rrf", s.rrf.toFixed(4))}
      {s.article_boost && item("boost", "제N조 ✓")}
      {item("rerank", s.rerank ?? "–")}
      {item("chunk", `#${result.chunk_index}`)}
    </div>
  );
}

/** Wrap every matched term in <mark>. Longest terms first, so 연차휴가 wins over 연차. */
function highlight(text: string, terms: string[]): ReactNode {
  const unique = [...new Set(terms)].filter(Boolean).sort((a, b) => b.length - a.length);
  if (unique.length === 0) return text;
  const pattern = new RegExp(`(${unique.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`, "gi");
  const lower = new Set(unique.map((t) => t.toLowerCase()));
  return text.split(pattern).map((part, i) =>
    lower.has(part.toLowerCase()) ? (
      <mark key={i} className="rounded-sm bg-yellow-200 px-0.5 text-inherit dark:bg-yellow-500/30">
        {part}
      </mark>
    ) : (
      part
    ),
  );
}
