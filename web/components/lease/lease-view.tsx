"use client";

import { ExternalLink, Languages, RotateCcw, Scale } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { FactsForm } from "@/components/lease/facts-form";
import { ReportView } from "@/components/lease/report-view";
import { UploadStep } from "@/components/lease/upload-step";
import { Button } from "@/components/ui/button";
import { useI18n } from "@/lib/i18n";
import { checkFacts, leaseError } from "@/lib/lease/api";
import type { Page } from "@/lib/lease/pages";
import type { Extraction, Facts, SignedReport } from "@/lib/lease/types";
import { cn } from "@/lib/utils";

const RESOURCES = [
  ["hug", "https://www.khug.or.kr/jeonse/"],
  ["iros", "https://www.iros.go.kr/"],
  ["molit", "https://rt.molit.go.kr/"],
  ["support", "https://jeonse.kgeop.go.kr/"],
] as const;
const STEPS = ["upload", "review", "report"] as const;
const NO_PAGES: { contract: Page[]; registry: Page[] } = { contract: [], registry: [] };

/**
 * /lease: upload -> confirm the facts -> report. All state is in this component (the browser's
 * memory): the server keeps nothing, and leaving the page deletes everything.
 */
export function LeaseView() {
  const { t, locale, setLocale } = useI18n();
  const [pages, setPages] = useState(NO_PAGES);
  const [redacted, setRedacted] = useState<Blob[]>([]);
  const [extraction, setExtraction] = useState<Extraction | null>(null);
  const [facts, setFacts] = useState<Facts | null>(null); // the last facts that were checked
  const [signed, setSigned] = useState<SignedReport | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const top = useRef<HTMLDivElement>(null);

  const step = signed ? "report" : extraction ? "review" : "upload";
  const reportId = signed?.report.id;
  useEffect(() => {
    if (step !== "upload") top.current?.scrollIntoView();
  }, [step, reportId]);

  async function check(next: Facts) {
    setBusy(true);
    setError(null);
    try {
      const result = await checkFacts(next);
      setFacts(next);
      setSigned(result);
    } catch (err) {
      setError(leaseError(err));
    } finally {
      setBusy(false);
    }
  }

  function restart() {
    setPages(NO_PAGES);
    setRedacted([]);
    setExtraction(null);
    setFacts(null);
    setSigned(null);
    setError(null);
  }

  const disclaimer = (
    <p className="flex gap-2 rounded-xl border bg-muted/60 p-3 text-sm leading-relaxed font-medium" role="note" data-testid="lease-disclaimer">
      <Scale className="mt-0.5 size-4 shrink-0" aria-hidden /> {t("lease.disclaimer")}
    </p>
  );
  const failure = error && (
    <p className="rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-sm text-destructive" role="alert" data-testid="lease-error">
      {error}
    </p>
  );

  return (
    <main className="mx-auto flex w-full max-w-3xl flex-col gap-5 p-4 pb-12 sm:p-8">
      <header className="flex flex-col gap-3">
        <div className="flex items-center justify-between">
          <Link href="/" className="text-sm text-muted-foreground">
            {t("lease.home")}
          </Link>
          <Button variant="outline" onClick={() => setLocale(locale === "ko" ? "en" : "ko")} aria-label={t("lease.language")} data-testid="lease-language">
            <Languages /> {locale === "ko" ? "English" : "한국어"}
          </Button>
        </div>
        <h1 className="text-2xl font-bold break-keep sm:text-3xl">{t("lease.title")}</h1>
        {step === "upload" && (
          <div className="flex flex-col gap-1 leading-relaxed text-muted-foreground">
            <p>{t("lease.intro1")}</p>
            <p>{t("lease.intro2")}</p>
            <p>{t("lease.intro3")}</p>
          </div>
        )}
        {disclaimer}
      </header>

      <div ref={top} className="scroll-mt-4">
        <ol className="grid grid-cols-3 gap-2 text-center text-sm" aria-label={t("lease.steps.label")}>
          {STEPS.map((name, i) => (
            <li
              key={name}
              aria-current={name === step ? "step" : undefined}
              className={cn("border-t-4 pt-1.5", i <= STEPS.indexOf(step) ? "border-primary font-medium" : "text-muted-foreground")}
            >
              {i + 1}. {t(`lease.steps.${name}`)}
            </li>
          ))}
        </ol>
      </div>

      {step === "upload" && (
        <UploadStep
          pages={pages}
          setPages={setPages}
          onDone={(result, blobs) => {
            setRedacted(blobs);
            setPages(NO_PAGES); // the originals are not needed any more
            setExtraction(result);
          }}
        />
      )}

      {step === "review" && extraction && (
        <section className="flex flex-col gap-4">
          <div className="flex flex-col gap-1">
            <h2 className="text-xl font-semibold">{t("lease.review.title")}</h2>
            <p className="leading-relaxed text-muted-foreground">{t("lease.review.body")}</p>
          </div>
          {extraction.injection_flagged && <p className="rounded-lg border p-3 text-sm">{t("lease.review.injection")}</p>}
          <FactsForm initial={extraction} needsReview={extraction.needs_review} mode="confirm" busy={busy} onSubmit={check} />
          {failure}
          <Button variant="ghost" onClick={restart}>
            <RotateCcw /> {t("lease.review.back")}
          </Button>
        </section>
      )}

      {signed && facts && (
        <>
          {/* A new report starts a new chat and a new form. */}
          <ReportView key={signed.report.id} signed={signed} redacted={redacted}>
            <FactsForm initial={facts} needsReview={[]} mode="rerun" busy={busy} onSubmit={check} />
            {failure}
          </ReportView>
          <Button variant="outline" onClick={restart}>
            <RotateCcw /> {t("lease.report.restart")}
          </Button>
        </>
      )}

      <footer className="flex flex-col gap-4">
        <section className="flex flex-col gap-2 rounded-xl border p-4 text-sm">
          <h2 className="font-semibold">{t("lease.resources.title")}</h2>
          <ul className="flex flex-col gap-2">
            {RESOURCES.map(([key, url]) => (
              <li key={key}>
                <a href={url} target="_blank" rel="noreferrer" className="inline-flex items-start gap-1.5 underline underline-offset-4">
                  {t(`lease.resources.${key}`)} <ExternalLink className="mt-0.5 size-3.5 shrink-0" aria-hidden />
                </a>
              </li>
            ))}
            <li>
              <a href="tel:1566-9009" className="underline underline-offset-4">
                {t("lease.resources.phone")}
              </a>
            </li>
          </ul>
        </section>
        {step !== "upload" && disclaimer}
        <Link href="/privacy" className="text-center text-xs text-muted-foreground underline">
          {t("lease.upload.privacyLink")}
        </Link>
      </footer>
    </main>
  );
}
