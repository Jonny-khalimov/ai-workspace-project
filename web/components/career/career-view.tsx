"use client";

import { RotateCcw, Scale } from "lucide-react";
import dynamic from "next/dynamic";
import { useEffect, useRef, useState } from "react";

import { CareerForm } from "@/components/career/career-form";
import { StepLoading } from "@/components/site/step-loading";
import { Button } from "@/components/ui/button";
import type { CareerInput } from "@/lib/career/api";
import type { SignedReport } from "@/lib/career/types";
import { useI18n } from "@/lib/i18n";
import { pick } from "@/lib/public-page";

// The report (and its Q&A panel) only appears after an analysis: it loads then, not with the page.
const CareerReportView = dynamic(() => import("@/components/career/career-report").then((m) => m.CareerReportView), {
  loading: () => <StepLoading />,
});

const EMPTY: CareerInput = { resume: null, letter: null, letterText: "", posting: [], postingText: "", links: "", portfolio: null };

/** /career: form -> report (the page title is server-rendered in app/career/page.tsx).
 * All state is in this component: the server keeps nothing. */
export function CareerView() {
  const { t, locale } = useI18n();
  const [input, setInput] = useState(EMPTY);
  const [signed, setSigned] = useState<SignedReport | null>(null);
  const top = useRef<HTMLDivElement>(null);

  const reportId = signed?.report.id;
  useEffect(() => {
    if (reportId) top.current?.scrollIntoView();
  }, [reportId]);

  return (
    <div ref={top} className="flex scroll-mt-header flex-col gap-5">
      <header className="flex flex-col gap-3">
        {!signed && <p className="leading-relaxed text-muted-foreground">{t("career.intro")}</p>}
        <p className="flex gap-2 rounded-xl border bg-muted/60 p-3 text-sm leading-relaxed font-medium" role="note" data-testid="career-disclaimer">
          <Scale className="mt-0.5 size-4 shrink-0" aria-hidden /> {signed ? pick(signed.report.disclaimer, locale) : t("career.disclaimer")}
        </p>
      </header>

      {signed ? (
        <>
          <Button variant="ghost" className="w-fit" onClick={() => setSigned(null)} data-testid="career-restart">
            <RotateCcw /> {t("career.report.restart")}
          </Button>
          <CareerReportView key={signed.report.id} signed={signed} />
        </>
      ) : (
        <CareerForm input={input} setInput={setInput} onDone={setSigned} />
      )}

    </div>
  );
}
