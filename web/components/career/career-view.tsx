"use client";

import { Languages, RotateCcw, Scale } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { CareerForm } from "@/components/career/career-form";
import { CareerReportView } from "@/components/career/career-report";
import { Button } from "@/components/ui/button";
import type { CareerInput } from "@/lib/career/api";
import type { SignedReport } from "@/lib/career/types";
import { useI18n } from "@/lib/i18n";
import { pick } from "@/lib/public-page";

const EMPTY: CareerInput = { resume: null, letter: null, letterText: "", posting: [], postingText: "", links: "", portfolio: null };

/** /career: form -> report. All state is in this component: the server keeps nothing. */
export function CareerView() {
  const { t, locale, setLocale } = useI18n();
  const [input, setInput] = useState(EMPTY);
  const [signed, setSigned] = useState<SignedReport | null>(null);
  const top = useRef<HTMLElement>(null);

  const reportId = signed?.report.id;
  useEffect(() => {
    if (reportId) top.current?.scrollIntoView();
  }, [reportId]);

  return (
    <main ref={top} className="mx-auto flex w-full max-w-3xl flex-col gap-5 p-4 pb-12 sm:p-8">
      <header className="flex flex-col gap-3">
        <div className="flex items-center justify-between">
          <Link href="/" className="text-sm text-muted-foreground">
            {t("lease.home")}
          </Link>
          <Button variant="outline" onClick={() => setLocale(locale === "ko" ? "en" : "ko")} aria-label={t("lease.language")} data-testid="career-language">
            <Languages /> {locale === "ko" ? "English" : "한국어"}
          </Button>
        </div>
        <h1 className="text-2xl font-bold break-keep sm:text-3xl">{t("career.title")}</h1>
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

      <footer className="text-center text-xs text-muted-foreground">
        <Link href="/privacy" className="underline">
          {t("lease.upload.privacyLink")}
        </Link>
      </footer>
    </main>
  );
}
