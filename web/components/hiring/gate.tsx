"use client";

import { Scale, ShieldX } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";

import { getHiringInfo, type HiringInfo } from "@/lib/hiring";
import { useI18n } from "@/lib/i18n";
import { pick } from "@/lib/public-page";
import { useWorkspace } from "@/lib/workspace";

/** Only a friendly message: the API and the database refuse everybody without the permission anyway. */
export function HiringGate({ children }: { children: ReactNode }) {
  const { t } = useI18n();
  const { me } = useWorkspace();
  if (me.canHire) return children;
  return (
    <div className="m-auto flex max-w-sm flex-col items-center gap-3 p-8 text-center" data-testid="hiring-denied">
      <ShieldX className="size-8 text-muted-foreground" aria-hidden />
      <p className="text-sm text-muted-foreground">{t("hiring.denied")}</p>
    </div>
  );
}

/** On every screen with a score. */
export function HumanBanner({ text }: { text?: string }) {
  const { t } = useI18n();
  return (
    <p className="flex gap-2 rounded-xl border border-amber-300 bg-amber-50 p-3 text-sm leading-relaxed font-medium text-amber-950 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-100" role="note" data-testid="human-banner">
      <Scale className="mt-0.5 size-4 shrink-0" aria-hidden /> {text ?? t("hiring.banner")}
    </p>
  );
}

/** The legal rules behind the tool, with the official sources (api/core/career/data/legal.json). */
export function LegalNotes() {
  const { t, locale } = useI18n();
  const [info, setInfo] = useState<HiringInfo | null>(null);
  useEffect(() => {
    let stale = false;
    getHiringInfo().then((next) => !stale && setInfo(next), () => undefined); // a help text: no error needed
    return () => {
      stale = true;
    };
  }, []);
  if (!info) return null;
  return (
    <details className="rounded-xl border p-4 text-sm" data-testid="legal-notes">
      <summary className="cursor-pointer font-medium">{t("hiring.legal.title")}</summary>
      <ul className="mt-3 flex flex-col gap-4">
        {info.notes.map((note) => (
          <li key={note.id} className="flex flex-col gap-1.5 leading-relaxed" data-testid="legal-note">
            <p>{pick(note.text, locale)}</p>
            <p className="flex flex-wrap gap-x-3 gap-y-1 text-xs">
              {note.sources.map((s) => (
                <a key={`${s.url}-${s.article}`} href={s.url} target="_blank" rel="noreferrer" className="text-muted-foreground underline underline-offset-2">
                  {locale === "ko" ? s.title_ko : s.title_en} {s.article}
                </a>
              ))}
            </p>
          </li>
        ))}
      </ul>
      <p className="mt-4 text-xs text-muted-foreground">{t("hiring.legal.reviewed", { date: info.reviewed_on, days: info.retention_days })}</p>
    </details>
  );
}
