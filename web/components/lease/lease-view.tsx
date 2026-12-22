"use client";

import { ExternalLink, RotateCcw, Scale } from "lucide-react";
import dynamic from "next/dynamic";
import { useEffect, useRef, useState } from "react";


import { ErrorState } from "@/components/error-state";
import { UploadStep } from "@/components/lease/upload-step";
import { StepLoading } from "@/components/site/step-loading";
import { Button } from "@/components/ui/button";
import { useI18n } from "@/lib/i18n";
import { checkFacts, leaseError } from "@/lib/lease/api";
import type { Page } from "@/lib/lease/pages";
import type { Extraction, Facts, SignedReport } from "@/lib/lease/types";
import { cn } from "@/lib/utils";

// Steps 2 and 3 load when the visitor gets there: the first screen only needs the upload step.
const FactsForm = dynamic(() => import("@/components/lease/facts-form").then((m) => m.FactsForm), { loading: () => <StepLoading /> });
const ReportView = dynamic(() => import("@/components/lease/report-view").then((m) => m.ReportView), { loading: () => <StepLoading /> });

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
  const { t } = useI18n();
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
  const failure = error && <ErrorState compact message={error} testId="lease-error" />;

  return (
    <div className="flex flex-col gap-5">
      <header className="flex flex-col gap-3">
        {step === "upload" && (
          <div className="flex flex-col gap-1 leading-relaxed text-muted-foreground">
            <p>{t("lease.intro1")}</p>
            <p>{t("lease.intro2")}</p>
            <p>{t("lease.intro3")}</p>
          </div>
        )}
        {disclaimer}
      </header>

      <div ref={top} className="scroll-mt-header">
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
      </footer>
    </div>
  );
}
