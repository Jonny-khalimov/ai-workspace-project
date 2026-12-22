"use client";

import { Loader2 } from "lucide-react";

import { useI18n } from "@/lib/i18n";

/** Placeholder while the code of the next step downloads (usually a fraction of a second). */
export function StepLoading() {
  const { t } = useI18n();
  return (
    <div className="flex min-h-40 items-center justify-center rounded-xl border bg-surface" role="status">
      <Loader2 className="size-5 animate-spin text-muted-foreground" aria-hidden />
      <span className="sr-only">{t("common.loading")}</span>
    </div>
  );
}
