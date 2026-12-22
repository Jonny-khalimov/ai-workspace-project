"use client";

import { Download, FileText, Languages, Loader2, RotateCw, TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { ErrorState } from "@/components/error-state";
import { MarkdownTable } from "@/components/documents/markdown-table";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { errorMessage } from "@/lib/api";
import type { Block, ParsedDocument } from "@/lib/documents";
import { useI18n } from "@/lib/i18n";
import {
  type TranslatedBlock,
  type Translation,
  type TranslationEstimate,
  downloadTranslation,
  getTranslation,
  getTranslationEstimate,
  isRunning,
  startTranslation,
} from "@/lib/translation";
import { cn } from "@/lib/utils";

const POLL_MS = 2000;
/** Above this many AI calls we show an extra "this is a big document" note before starting. */
const LARGE_CALLS = 20;

type Props = {
  documentId: string;
  title: string;
  /** The document version (updated_at): a new version needs a new translation. */
  version: string;
  parsed: ParsedDocument;
};

/**
 * Feature 2: "Translate to English" + the side-by-side view.
 *
 * Each row is one block: Korean original on the left, English on the right (stacked on
 * mobile). Because a row holds both sides, they always scroll together and a Korean block
 * always sits next to its translation, even when one side is much longer.
 */
export function TranslationView({ documentId, title, version, parsed }: Props) {
  const { t } = useI18n();
  const [translation, setTranslation] = useState<Translation | null | undefined>(undefined); // undefined = loading
  const [estimate, setEstimate] = useState<TranslationEstimate | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [downloading, setDownloading] = useState<"docx" | "md" | null>(null);
  const [tick, setTick] = useState(0);

  // Load the translation of this version (and the estimate when there is none yet).
  useEffect(() => {
    let stale = false;
    (async () => {
      const current = await getTranslation(documentId);
      const cost = current === null || current.status !== "done" ? await getTranslationEstimate(documentId) : null;
      return { current, cost };
    })()
      .then(({ current, cost }) => {
        if (stale) return;
        setTranslation(current);
        if (cost) setEstimate(cost);
        setError(null);
      })
      .catch((err: unknown) => {
        if (stale) return;
        setError(errorMessage(err, t("common.unknownError")));
        setTranslation((prev) => prev ?? null);
      });
    return () => {
      stale = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [documentId, version, tick]);

  // Poll while the job runs (progress is saved after every batch).
  const running = isRunning(translation ?? null);
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => setTick((n) => n + 1), POLL_MS);
    return () => clearInterval(timer);
  }, [running]);

  async function start(retry = false) {
    setStarting(true);
    try {
      setTranslation(await startTranslation(documentId, retry));
      setTick((n) => n + 1);
    } catch (err) {
      toast.error(errorMessage(err, t("common.unknownError")));
    } finally {
      setStarting(false);
    }
  }

  async function download(format: "docx" | "md") {
    setDownloading(format);
    try {
      await downloadTranslation(documentId, format, title);
    } catch (err) {
      toast.error(errorMessage(err, t("common.unknownError")));
    } finally {
      setDownloading(null);
    }
  }

  const disclaimer = (
    <p
      className="flex items-start gap-1.5 rounded-md bg-warning-subtle p-2 text-sm font-medium text-warning-foreground"
      role="note"
      data-testid="translation-disclaimer"
    >
      <TriangleAlert className="mt-0.5 size-4 shrink-0" />
      {t("translation.disclaimer")}
    </p>
  );

  if (translation === undefined) return <p className="text-sm text-muted-foreground">{t("common.loading")}</p>;

  // --- no translation of this version yet: explain the cost, then start -----------------------
  if (translation === null) {
    const limitReached = estimate ? estimate.used_today >= estimate.daily_limit : false;
    return (
      <div className="flex flex-col gap-3 rounded-lg border p-4 sm:p-6" data-testid="translation-intro">
        <p className="flex items-center gap-2 font-medium">
          <Languages className="size-4 text-primary" />
          {t("translation.introTitle")}
        </p>
        <p className="text-sm text-muted-foreground">{t("translation.introBody")}</p>
        {disclaimer}
        {error && <ErrorState compact message={error} onRetry={() => setTick((n) => n + 1)} />}
        {estimate ? (
          <div className="flex flex-col gap-1 text-sm">
            <p data-testid="translation-estimate">
              {t("translation.estimate", { blocks: estimate.blocks, calls: estimate.estimated_calls })}
            </p>
            <p className="text-muted-foreground">
              {t("translation.usedToday", { used: estimate.used_today, limit: estimate.daily_limit })}
            </p>
            {estimate.too_large ? (
              <p className="text-destructive">{t("translation.tooLarge", { max: estimate.max_calls })}</p>
            ) : estimate.estimated_calls > LARGE_CALLS ? (
              <p className="text-warning-foreground">{t("translation.largeWarning")}</p>
            ) : null}
            {limitReached && <p className="text-destructive">{t("translation.limitReached")}</p>}
          </div>
        ) : (
          !error && <p className="text-sm text-muted-foreground">{t("common.loading")}</p>
        )}
        <div>
          <Button
            onClick={() => void start()}
            disabled={starting || !estimate || estimate.too_large || limitReached}
            data-testid="translation-start"
          >
            {starting ? <Loader2 className="animate-spin" /> : <Languages />}
            {starting ? t("translation.starting") : t("translation.start")}
          </Button>
        </div>
      </div>
    );
  }

  // --- a translation exists (running, finished, partial or failed) ---------------------------
  const byOrder = new Map<number, TranslatedBlock>(translation.blocks.map((b) => [b.order, b]));
  const blocks = parsed.blocks.filter((b) => b.text.trim());
  const percent = translation.total_blocks ? Math.round((translation.done_blocks / translation.total_blocks) * 100) : 0;
  const canRetry = !running && (translation.status === "partial" || translation.status === "failed" || translation.flagged_blocks > 0);
  const canDownload = translation.status === "done" || translation.status === "partial";

  return (
    <div className="flex flex-col gap-3" data-testid="translation-view">
      {disclaimer}
      <div className="flex flex-wrap items-center gap-2">
        {running ? (
          <div className="flex min-w-60 flex-1 flex-col gap-1" role="status">
            <span className="flex items-center gap-1.5 text-sm text-muted-foreground">
              <Loader2 className="size-3.5 animate-spin" />
              {t("translation.running", { done: translation.done_blocks, total: translation.total_blocks })}
            </span>
            <Progress value={percent} aria-label={t("translation.progress")} />
          </div>
        ) : (
          <p className="flex-1 text-sm text-muted-foreground" data-testid="translation-status">
            {translation.status === "done"
              ? t("translation.done", { n: translation.total_blocks })
              : translation.status === "partial"
                ? t("translation.partial")
                : translation.status === "failed"
                  ? t("translation.failed")
                  : null}
            {translation.flagged_blocks > 0 && (
              <span className="ml-2 text-warning-foreground">
                {t("translation.flaggedCount", { n: translation.flagged_blocks })}
              </span>
            )}
          </p>
        )}
        {canRetry && (
          <Button size="sm" variant="outline" onClick={() => void start(true)} disabled={starting}>
            <RotateCw />
            {t("translation.retry")}
          </Button>
        )}
        <Button
          size="sm"
          variant="outline"
          onClick={() => void download("docx")}
          disabled={!canDownload || downloading !== null}
          data-testid="translation-download-docx"
        >
          {downloading === "docx" ? <Loader2 className="animate-spin" /> : <Download />}
          {t("translation.downloadDocx")}
        </Button>
        <Button
          size="sm"
          variant="outline"
          onClick={() => void download("md")}
          disabled={!canDownload || downloading !== null}
          data-testid="translation-download-md"
        >
          {downloading === "md" ? <Loader2 className="animate-spin" /> : <FileText />}
          {t("translation.downloadMd")}
        </Button>
      </div>
      {translation.error && !running && <p className="text-sm text-destructive">{translation.error}</p>}

      <div className="max-h-[75vh] overflow-y-auto rounded-lg border" data-testid="side-by-side">
        <div className="sticky top-0 z-10 hidden grid-cols-2 border-b bg-background/95 text-xs font-medium text-muted-foreground backdrop-blur md:grid">
          <span className="px-4 py-2">{t("translation.korean")}</span>
          <span className="border-l px-4 py-2">{t("translation.english")}</span>
        </div>
        {blocks.map((block) => (
          <Row key={block.order} block={block} translated={byOrder.get(block.order)} running={running} />
        ))}
      </div>
    </div>
  );
}

function Row({ block, translated, running }: { block: Block; translated?: TranslatedBlock; running: boolean }) {
  const { t } = useI18n();
  const flagged = translated?.status === "flagged";
  const failed = translated?.status === "failed";
  return (
    <div
      className={cn("grid border-b last:border-b-0 md:grid-cols-2", flagged && "bg-warning-subtle")}
      data-testid="translation-row"
      data-status={translated?.status ?? "pending"}
    >
      <div lang="ko" className="min-w-0 px-4 py-3">
        <BlockText type={block.type} text={block.text} />
      </div>
      <div lang="en" className="min-w-0 border-t border-dashed px-4 py-3 md:border-t-0 md:border-l md:border-solid">
        {translated === undefined ? (
          <p className="text-sm text-muted-foreground">{running ? t("translation.waiting") : "—"}</p>
        ) : failed ? (
          <p className="text-sm text-muted-foreground italic">{t("translation.notTranslated")}</p>
        ) : (
          <BlockText type={translated.type} text={translated.text} />
        )}
        {flagged && (
          <Badge variant="outline" className="mt-2 border-warning-border text-warning-foreground">
            <TriangleAlert />
            {translated.missing_numbers.length
              ? t("translation.flaggedBlock", { numbers: translated.missing_numbers.join(", ") })
              : t("translation.flaggedNoNumbers")}
          </Badge>
        )}
      </div>
    </div>
  );
}

function BlockText({ type, text }: { type: Block["type"]; text: string }) {
  if (type === "heading") return <h3 className="text-base font-semibold break-words">{text}</h3>;
  if (type === "table") return <MarkdownTable markdown={text} />;
  if (type === "list") return <p className="border-l-2 pl-3 text-sm leading-relaxed whitespace-pre-wrap">{text}</p>;
  return <p className="text-sm leading-relaxed whitespace-pre-wrap break-words">{text}</p>;
}
