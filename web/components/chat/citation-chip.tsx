"use client";

import { PreviewCard } from "@base-ui/react/preview-card";
import { ChevronRight, FileText, Languages, Loader2, Mic } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import type { Citation } from "@/lib/chat";
import { useI18n } from "@/lib/i18n";
import { meetingHref, meetingLabel } from "@/lib/meetings";
import { pageLabel } from "@/lib/search";
import { type SnippetTranslation, translateSnippet } from "@/lib/translation";
import { useWorkspace } from "@/lib/workspace";

/** Where a citation opens. A meeting: the recording at that moment. A document: the document page decides PDF preview (at the page) vs. Chunks tab. */
export function citationHref(c: Citation): string {
  if (c.meeting) return meetingHref(c.meeting);
  const params = new URLSearchParams({ chunk: c.chunk_id });
  if (c.page_start != null) params.set("page", String(c.page_start));
  return `/workspace/documents/${c.document_id}?${params}`;
}

export function headingTrail(c: Citation): string[] {
  return c.heading_path.filter((h) => h !== c.document_title);
}

/**
 * The [n] chip inside an answer. Hover or keyboard focus shows a small card (document,
 * heading path, pages, snippet); clicking opens the source. It is a real link, so it also
 * works with middle-click / "open in new tab".
 *
 * Feature 2: in an English answer (`translate`), the citation still points at the KOREAN
 * original (the legally binding text); the card shows the Korean snippet and, below it, an
 * English translation fetched the first time the card opens (cached on the server).
 */
export function CitationChip({ citation: c, translate = false }: { citation: Citation; translate?: boolean }) {
  const { t } = useI18n();
  const { withTeam } = useWorkspace();
  const pages = c.meeting ? null : pageLabel(c.page_start, c.page_end);
  const title = c.meeting ? meetingLabel(c.meeting, t) : c.document_title;
  const Icon = c.meeting ? Mic : FileText;
  const trail = headingTrail(c);
  const [english, setEnglish] = useState<SnippetTranslation | "loading" | "error" | null>(null);

  function onOpenChange(open: boolean) {
    if (!open || !translate || (english !== null && english !== "error")) return;
    setEnglish("loading");
    translateSnippet(c.chunk_id)
      .then(setEnglish)
      .catch(() => setEnglish("error"));
  }

  return (
    <PreviewCard.Root onOpenChange={onOpenChange}>
      <PreviewCard.Trigger
        delay={150}
        closeDelay={100}
        render={<Link href={withTeam(citationHref(c))} prefetch={false} data-testid="citation-chip" />}
        aria-label={`${t("chat.source", { n: c.n })}: ${title}${trail.length ? `, ${trail.at(-1)}` : ""}`}
        className="mx-0.5 inline-flex h-4 min-w-4 -translate-y-0.5 items-center justify-center rounded bg-primary/10 px-1 align-middle text-[10px] font-semibold text-primary no-underline hover:bg-primary/20 focus-visible:outline-2 focus-visible:outline-ring"
      >
        {c.n}
      </PreviewCard.Trigger>
      <PreviewCard.Portal>
        <PreviewCard.Positioner sideOffset={6} className="z-50">
          <PreviewCard.Popup className="w-80 max-w-[calc(100vw-2rem)] origin-(--transform-origin) rounded-lg bg-popover p-3 text-sm text-popover-foreground shadow-md ring-1 ring-foreground/10 transition-[transform,opacity] data-ending-style:scale-95 data-ending-style:opacity-0 data-starting-style:scale-95 data-starting-style:opacity-0">
            <p className="flex items-center gap-1.5 font-medium">
              <Icon className="size-3.5 shrink-0 text-muted-foreground" />
              <span className="truncate">{title}</span>
              {pages && <span className="ml-auto shrink-0 text-xs text-muted-foreground">{pages}</span>}
            </p>
            {trail.length > 0 && (
              <p className="mt-1 flex flex-wrap items-center gap-0.5 text-xs text-muted-foreground">
                {trail.map((h, i) => (
                  <span key={i} className="flex items-center gap-0.5">
                    {i > 0 && <ChevronRight className="size-3" />}
                    <span className={i === trail.length - 1 ? "font-medium text-foreground" : undefined}>{h}</span>
                  </span>
                ))}
              </p>
            )}
            <p lang="ko" className="mt-2 line-clamp-4 text-xs leading-relaxed text-muted-foreground">{c.snippet}</p>
            {translate && (
              <div className="mt-2 border-t pt-2" data-testid="citation-translation">
                <p className="flex items-center gap-1 text-[11px] font-medium text-muted-foreground">
                  <Languages className="size-3" />
                  {t("translation.snippetLabel")}
                </p>
                {english === "loading" || english === null ? (
                  <p className="mt-1 flex items-center gap-1 text-xs text-muted-foreground">
                    <Loader2 className="size-3 animate-spin" />
                    {t("translation.snippetLoading")}
                  </p>
                ) : english === "error" ? (
                  <p className="mt-1 text-xs text-destructive">{t("translation.snippetError")}</p>
                ) : (
                  <p lang="en" className="mt-1 line-clamp-5 text-xs leading-relaxed">{english.translation}</p>
                )}
              </div>
            )}
            <p className="mt-2 text-xs text-primary">{t(c.meeting ? "meetings.openAtTime" : "chat.openSource")} →</p>
          </PreviewCard.Popup>
        </PreviewCard.Positioner>
      </PreviewCard.Portal>
    </PreviewCard.Root>
  );
}
