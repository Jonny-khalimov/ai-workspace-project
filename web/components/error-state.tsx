"use client";

import { RotateCcw, TriangleAlert } from "lucide-react";

import { Button } from "@/components/ui/button";
import { useI18n } from "@/lib/i18n";
import { cn } from "@/lib/utils";

/**
 * The one way we show "this could not load": a short title, a friendly message (from
 * errorMessage()/ApiError, so never a raw browser error) and a Retry button.
 * `compact` is the inline version for a panel or a form; the default fills an empty page area.
 */
export function ErrorState({
  message,
  onRetry,
  title,
  compact = false,
  className,
  testId = "error-state",
}: {
  message: string;
  onRetry?: () => void;
  title?: string;
  compact?: boolean;
  className?: string;
  /** Kept for the existing tests of forms (e.g. "lease-error"). */
  testId?: string;
}) {
  const { t } = useI18n();
  if (compact) {
    return (
      <div
        role="alert"
        className={cn("flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-danger-border bg-danger-subtle px-3 py-2 text-sm text-danger-foreground", className)}
        data-testid={testId}
      >
        <TriangleAlert className="size-4 shrink-0" aria-hidden />
        <p className="min-w-0 flex-1">{message}</p>
        {onRetry && (
          <Button variant="outline" size="sm" onClick={onRetry} data-testid="error-retry">
            <RotateCcw />
            {t("common.retry")}
          </Button>
        )}
      </div>
    );
  }
  return (
    <div role="alert" className={cn("mx-auto flex max-w-md flex-col items-center gap-3 px-4 py-10 text-center", className)} data-testid={testId}>
      <span className="grid size-12 place-items-center rounded-full bg-danger-subtle text-danger">
        <TriangleAlert className="size-6" aria-hidden />
      </span>
      <p className="text-base font-semibold">{title ?? t("errors.loadTitle")}</p>
      <p className="text-sm text-muted-foreground">{message}</p>
      {onRetry && (
        <Button variant="outline" onClick={onRetry} data-testid="error-retry">
          <RotateCcw />
          {t("common.retry")}
        </Button>
      )}
    </div>
  );
}
