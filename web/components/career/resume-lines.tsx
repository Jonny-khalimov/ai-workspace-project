"use client";

import type { Line } from "@/lib/career/types";
import { useI18n } from "@/lib/i18n";

const KINDS = ["name", "contact", "address", "birth", "school", "family", "protected", "links"] as const;

/** Exactly what the AI was allowed to read: the masked resume, with the line numbers of the evidence. */
export function ResumeLines({ lines, removed }: { lines: Line[]; removed: string[] }) {
  const { t } = useI18n();
  const names = KINDS.filter((kind) => removed.includes(kind)).map((kind) => t(`career.removed.${kind}`));
  return (
    <details className="rounded-xl border p-4" data-testid="resume-lines">
      <summary className="cursor-pointer font-medium">{t("career.lines.title")}</summary>
      <div className="mt-3 flex flex-col gap-3 text-sm">
        {names.length > 0 && <p data-testid="removed">{t("career.lines.removed", { kinds: names.join(", ") })}</p>}
        <ol className="flex flex-col gap-1 rounded-lg bg-muted/50 p-3">
          {lines.map((line) => (
            <li key={line.n} className="flex gap-3">
              <span className="w-7 shrink-0 text-right text-xs leading-5 text-muted-foreground tabular-nums">{line.n}</span>
              <span className="min-w-0 break-words">{line.text}</span>
            </li>
          ))}
        </ol>
      </div>
    </details>
  );
}
