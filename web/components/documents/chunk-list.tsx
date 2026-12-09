"use client";

import { ChevronRight, Repeat2, Search, TriangleAlert } from "lucide-react";
import { type Ref, useEffect, useRef, useState } from "react";

import { MarkdownTable } from "@/components/documents/markdown-table";
import { Badge } from "@/components/ui/badge";
import type { ChunkItem } from "@/lib/documents";
import { useI18n } from "@/lib/i18n";
import { cn } from "@/lib/utils";

/**
 * Debug view of how a document was chunked: one card per chunk, in order.
 * Repeated text (overlap from the previous chunk, a table's caption) is shown lighter,
 * so it is easy to see where each chunk really starts and ends.
 */
export function ChunkList({ chunks, focusChunkId = null }: { chunks: ChunkItem[]; focusChunkId?: string | null }) {
  const { t } = useI18n();
  const [showTerms, setShowTerms] = useState(false);
  const focusRef = useRef<HTMLElement | null>(null);

  // Opened from a citation or search result: bring that chunk into view.
  useEffect(() => {
    focusRef.current?.scrollIntoView({ block: "center" });
  }, [focusChunkId, chunks]);

  if (chunks.length === 0) {
    return <p className="text-sm text-muted-foreground">{t("doc.noChunks")}</p>;
  }
  const tables = chunks.filter((c) => c.chunk_type === "table").length;
  const sizes = chunks.map((c) => c.char_count ?? 0);
  const avg = Math.round(sizes.reduce((a, b) => a + b, 0) / sizes.length);

  return (
    <div className="flex flex-col gap-3">
      <p className="text-xs text-muted-foreground">
        {t("doc.chunkStats", { n: chunks.length, tables, avg, max: Math.max(...sizes) })} ·{" "}
        <span className="text-muted-foreground/60">{t("doc.chunkLegend")}</span>
      </p>
      <label className="flex w-fit cursor-pointer items-center gap-2 text-xs text-muted-foreground">
        <input
          type="checkbox"
          className="size-3.5 accent-primary"
          checked={showTerms}
          onChange={(e) => setShowTerms(e.target.checked)}
        />
        {t("doc.showTerms")}
      </label>
      {chunks.map((chunk) => (
        <ChunkCard
          key={chunk.id}
          chunk={chunk}
          showTerms={showTerms}
          focused={chunk.id === focusChunkId}
          ref={chunk.id === focusChunkId ? focusRef : undefined}
        />
      ))}
    </div>
  );
}

type ChunkCardProps = {
  chunk: ChunkItem;
  showTerms: boolean;
  focused: boolean;
  ref?: Ref<HTMLElement>;
};

function ChunkCard({ chunk, showTerms, focused, ref }: ChunkCardProps) {
  const { t } = useI18n();
  // Repeated text is shown lighter: the overlap copied from the previous chunk (inside
  // `content`), or a table's caption (stored separately in `context`, not part of the table).
  const overlap = chunk.content.slice(0, chunk.overlap_chars).trimEnd();
  const body = chunk.content.slice(chunk.overlap_chars);
  const repeated = chunk.context ?? overlap;
  const pages =
    chunk.page_start == null
      ? null
      : chunk.page_start === chunk.page_end
        ? `p.${chunk.page_start}`
        : `p.${chunk.page_start}–${chunk.page_end}`;

  return (
    <article
      ref={ref}
      aria-current={focused ? "true" : undefined}
      data-testid="chunk-card"
      data-chunk-id={chunk.id}
      className={cn("scroll-mt-4 rounded-xl border bg-card", focused && "ring-2 ring-primary")}
    >
      <header className="flex flex-wrap items-center gap-2 border-b px-3 py-2 text-xs">
        <span className="font-mono font-semibold">#{chunk.chunk_index}</span>
        <Badge variant={chunk.chunk_type === "table" ? "default" : "secondary"}>{chunk.chunk_type}</Badge>
        {pages && <Badge variant="outline">{pages}</Badge>}
        {chunk.injection_flagged && (
          <Badge
            variant="outline"
            className="gap-1 border-amber-500/50 bg-amber-500/10 text-amber-700 dark:text-amber-400"
            title={t("docs.injection.flaggedHint")}
          >
            <TriangleAlert className="size-3" />
            {t("docs.injection.chunk", { score: (chunk.injection_score ?? 1).toFixed(2) })}
          </Badge>
        )}
        <span className="ml-auto tabular-nums text-muted-foreground">
          {chunk.char_count} chars · ~{chunk.token_estimate} tokens
        </span>
      </header>

      {chunk.heading_path.length > 0 && (
        <nav aria-label={t("doc.headingPath")} className="flex flex-wrap items-center gap-0.5 px-3 pt-2 text-xs text-muted-foreground">
          {chunk.heading_path.map((title, i) => (
            <span key={i} className="flex items-center gap-0.5">
              {i > 0 && <ChevronRight className="size-3" />}
              <span className={cn(i === chunk.heading_path.length - 1 && "font-medium text-foreground")}>{title}</span>
            </span>
          ))}
        </nav>
      )}

      <div className="flex flex-col gap-2 px-3 py-2">
        {repeated && (
          <p className="flex gap-1.5 text-sm leading-relaxed whitespace-pre-wrap text-muted-foreground/60">
            <Repeat2 className="mt-1 size-3.5 shrink-0" aria-label={chunk.context ? "table context" : "overlap"} />
            <span>{repeated}</span>
          </p>
        )}
        {chunk.chunk_type === "table" ? (
          <MarkdownTable markdown={body} />
        ) : (
          <p className="text-sm leading-relaxed whitespace-pre-wrap">{body}</p>
        )}
        {showTerms && (
          <p className="flex gap-1.5 rounded-md bg-muted px-2 py-1.5 font-mono text-xs leading-relaxed text-muted-foreground">
            <Search className="mt-0.5 size-3 shrink-0" aria-label="search terms" />
            <span className="break-all">{chunk.search_terms || t("doc.noTerms")}</span>
          </p>
        )}
      </div>
    </article>
  );
}
