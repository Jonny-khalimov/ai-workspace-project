"use client";

import { RotateCcw, TriangleAlert } from "lucide-react";
import { useEffect } from "react";

import { Button } from "@/components/ui/button";
import { useI18n } from "@/lib/i18n";

/** Error boundary for every workspace page: a friendly message and a retry button. */
export default function WorkspaceError({ error, retry }: { error: unknown; retry: () => void }) {
  const { t } = useI18n();
  useEffect(() => {
    console.error(error);
  }, [error]);
  return (
    <div className="m-auto flex max-w-md flex-col items-center gap-3 p-8 text-center" role="alert">
      <span className="flex size-12 items-center justify-center rounded-full bg-destructive/10 text-destructive">
        <TriangleAlert className="size-6" />
      </span>
      <h1 className="text-lg font-semibold">{t("errors.title")}</h1>
      <p className="text-sm text-muted-foreground">{t("errors.body")}</p>
      <Button onClick={() => retry()}>
        <RotateCcw />
        {t("common.retry")}
      </Button>
    </div>
  );
}
