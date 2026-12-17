"use client";

import { Quote } from "lucide-react";

import type { Evidence } from "@/lib/career/types";
import { useI18n } from "@/lib/i18n";

/** "L12" = a line of the resume. Anything else is a file, a page or a site of the portfolio. */
export function EvidenceList({ items, max = 4 }: { items: Evidence[]; max?: number }) {
  const { t } = useI18n();
  if (!items.length) return null;
  return (
    <ul className="flex flex-col gap-1 text-xs text-muted-foreground" aria-label={t("career.evidence")} data-testid="evidence">
      {items.slice(0, max).map((e, i) => {
        const line = /^L(\d+)$/.exec(e.ref);
        const place = line ? t("career.line", { n: line[1] }) : e.ref;
        return (
          <li key={`${e.ref}-${i}`} className="flex gap-1.5">
            <Quote className="mt-0.5 size-3 shrink-0" aria-hidden />
            <span className="min-w-0 break-words">
              {e.quote && <span className="text-foreground/80">{e.quote.replace(/^[•·*-]\s*/, "")} </span>}
              <span className="whitespace-nowrap">
                ({place}
                {e.page ? `, ${t("career.page", { n: e.page })}` : ""})
              </span>
            </span>
          </li>
        );
      })}
    </ul>
  );
}
