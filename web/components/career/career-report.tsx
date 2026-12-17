"use client";

import { Download, FolderLock, Loader2 } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useEffect, useState } from "react";
import { toast } from "sonner";

import { AskPanel } from "@/components/ask-panel";
import { EvidenceList } from "@/components/career/evidence";
import { MatchSection } from "@/components/career/match-section";
import { PortfolioSection } from "@/components/career/portfolio-section";
import { QuestionsSection } from "@/components/career/questions-section";
import { ResumeLines } from "@/components/career/resume-lines";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { askQuestion, careerError, exportReport } from "@/lib/career/api";
import type { CareerReport, LetterReview, SignedReport } from "@/lib/career/types";
import { uploadDocument } from "@/lib/documents";
import { useI18n } from "@/lib/i18n";
import { optionalToken, pick, saveFile } from "@/lib/public-page";
import { listTeams } from "@/lib/teams";

/**
 * The report, in a fixed order: score -> gaps -> resume -> 자기소개서 -> portfolio -> interview questions.
 * The questions are always the last section. Switching the language needs no new request.
 */
export function CareerReportView({ signed }: { signed: SignedReport }) {
  const { t, locale } = useI18n();
  const { report } = signed;
  const job = [report.posting.company, report.posting.title].filter(Boolean).join(" · ");
  return (
    <div className="flex flex-col gap-5" data-testid="career-report">
      {job && <p className="text-lg font-semibold break-words">{job}</p>}
      {report.injection_flagged && <p className="rounded-lg border p-3 text-sm">{t("career.report.injection")}</p>}
      <Downloads signed={signed} />
      <MatchSection match={report.match} />
      <ResumeLines lines={report.lines} removed={report.removed} />
      <Gaps report={report} />

      <Section title={t("career.improvements.title")} hint={t("career.improvements.hint")} testId="improvements-section">
        {report.advice.improvements.map((item, i) => (
          <article key={i} className="flex flex-col gap-1.5 rounded-lg border p-3" data-testid="improvement">
            <h3 className="font-medium break-words">{pick(item.title, locale)}</h3>
            <p className="text-sm leading-relaxed break-words text-muted-foreground">{pick(item.detail, locale)}</p>
            <EvidenceList items={item.evidence} />
            {item.example && <Rewrite title={t("career.improvements.example")} text={item.example} />}
          </article>
        ))}
        {report.advice.improvements.length === 0 && <p className="text-sm text-muted-foreground">{t("career.improvements.none")}</p>}
      </Section>

      {report.letter.length > 0 && (
        <Section title={t("career.letter.title")} hint={t("career.letter.hint")} testId="letter-section">
          {report.letter.map((entry) => (
            <LetterCard key={entry.item.id} entry={entry} />
          ))}
        </Section>
      )}

      {report.portfolio && <PortfolioSection review={report.portfolio} />}
      <AskPanel page="career" onAsk={(...args) => askQuestion(signed, ...args)} errorText={careerError} />
      {/* Always last. */}
      <QuestionsSection questions={report.questions} view="seeker" />
    </div>
  );
}

function Section({ title, hint, testId, children }: { title: string; hint: string; testId: string; children: ReactNode }) {
  return (
    <Card data-testid={testId}>
      <CardHeader>
        <CardTitle>
          <h2 className="text-lg">{title}</h2>
        </CardTitle>
        <CardDescription>{hint}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">{children}</CardContent>
    </Card>
  );
}

function Rewrite({ title, text }: { title: string; text: string }) {
  return (
    <div className="rounded-lg bg-muted/60 p-3 text-sm">
      <p className="text-xs font-semibold text-muted-foreground">{title}</p>
      <p className="mt-1 leading-relaxed break-words whitespace-pre-wrap">{text}</p>
    </div>
  );
}

function Gaps({ report }: { report: CareerReport }) {
  const { t, locale } = useI18n();
  return (
    <Section title={t("career.gaps.title")} hint={t("career.gaps.hint")} testId="gaps-section">
      {report.advice.gaps.map((gap) => (
        <article key={gap.id} className="flex flex-col gap-2 rounded-lg border p-3" data-testid="gap">
          <div className="flex items-start gap-2">
            <h3 className="min-w-0 flex-1 font-medium break-words">{gap.text}</h3>
            <Badge variant="outline">{t(gap.required ? "career.required" : "career.preferred")}</Badge>
            <Badge variant="secondary">{t(`career.match.status.${gap.status}`)}</Badge>
          </div>
          <dl className="flex flex-col gap-2 text-sm leading-relaxed">
            <div>
              <dt className="text-xs font-semibold text-muted-foreground">{t("career.gaps.show")}</dt>
              <dd className="break-words">{pick(gap.show, locale)}</dd>
            </div>
            <div>
              <dt className="text-xs font-semibold text-muted-foreground">{t("career.gaps.learn")}</dt>
              <dd className="break-words">{pick(gap.learn, locale)}</dd>
            </div>
          </dl>
        </article>
      ))}
      {report.advice.gaps.length === 0 && <p className="text-sm text-muted-foreground">{t("career.gaps.none")}</p>}
    </Section>
  );
}

function LetterCard({ entry: { item, feedback } }: { entry: LetterReview }) {
  const { t, locale } = useI18n();
  const over = item.limit !== null && item.with_spaces > item.limit;
  return (
    <article className="flex flex-col gap-2 rounded-lg border p-3" data-testid="letter-item" data-kind={item.kind}>
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="font-medium break-words">{item.title || t(`career.letter.kind.${item.kind}`)}</h3>
        <Badge variant="outline">{t(`career.letter.kind.${item.kind}`)}</Badge>
      </div>
      <p className="text-sm text-muted-foreground tabular-nums" data-testid="letter-count">
        {t("career.letter.count", { spaces: item.with_spaces, none: item.without_spaces })}
        {item.limit !== null && <span className={over ? "font-medium text-destructive" : undefined}> · {t(over ? "career.letter.over" : "career.letter.within", { n: item.limit })}</span>}
      </p>
      <details className="text-sm">
        <summary className="cursor-pointer text-muted-foreground">{t("career.letter.original")}</summary>
        <p className="mt-1 leading-relaxed break-words whitespace-pre-wrap">{item.text}</p>
      </details>
      {feedback ? (
        <div className="flex flex-col gap-2 text-sm leading-relaxed">
          <p className="break-words">
            <span className="font-semibold">{t("career.letter.good")}</span> {pick(feedback.good, locale)}
          </p>
          <p className="break-words">
            <span className="font-semibold">{t("career.letter.improve")}</span> {pick(feedback.improve, locale)}
          </p>
          {feedback.rewrite && <Rewrite title={t("career.letter.rewrite")} text={feedback.rewrite} />}
          {feedback.rejected && <p className="text-xs text-muted-foreground">{t("career.letter.rejected")}</p>}
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">{t("career.letter.noFeedback")}</p>
      )}
    </article>
  );
}

function Downloads({ signed }: { signed: SignedReport }) {
  const { t, locale } = useI18n();
  const [busy, setBusy] = useState<"pdf" | "docx" | "save" | null>(null);
  const [loggedIn, setLoggedIn] = useState(false);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    optionalToken().then((token) => setLoggedIn(token !== null), () => setLoggedIn(false));
  }, []);

  async function run(action: "pdf" | "docx" | "save", work: () => Promise<void>) {
    setBusy(action);
    try {
      await work();
    } catch (err) {
      toast.error(careerError(err));
    } finally {
      setBusy(null);
    }
  }
  const get = (format: "pdf" | "docx") => run(format, async () => saveFile(await exportReport(signed, format, locale)));

  // The normal private upload of the document assistant, with its own checks and RLS.
  const save = () =>
    run("save", async () => {
      const team = (await listTeams()).find((item) => item.is_member);
      if (!team) {
        toast.error(t("lease.report.noTeam"));
        return;
      }
      await uploadDocument(team.id, await exportReport(signed, "pdf", locale), () => {}, "private");
      setSaved(true);
      toast.success(t("career.report.saved"));
    });

  const icon = (action: typeof busy, Icon: typeof Download) => (busy === action ? <Loader2 className="animate-spin" /> : <Icon />);
  return (
    <div className="flex flex-col gap-2">
      <div className="grid grid-cols-2 gap-2 sm:flex">
        <Button size="lg" disabled={busy !== null} onClick={() => get("pdf")} data-testid="download-pdf">
          {icon("pdf", Download)} {t("lease.report.download")}
        </Button>
        <Button size="lg" variant="outline" disabled={busy !== null} onClick={() => get("docx")} data-testid="download-docx">
          {icon("docx", Download)} {t("lease.report.downloadDocx")}
        </Button>
        {loggedIn && (
          <Button size="lg" variant="outline" className="col-span-2" disabled={busy !== null || saved} onClick={save} data-testid="career-save">
            {icon("save", FolderLock)} {t("lease.report.save")}
          </Button>
        )}
      </div>
      {saved ? (
        <p className="text-sm" role="status" data-testid="career-saved">
          {t("career.report.saved")}{" "}
          <Link href="/workspace/documents" className="underline underline-offset-4">
            {t("lease.report.openDocuments")}
          </Link>
        </p>
      ) : (
        <p className="text-xs text-muted-foreground">{t("career.report.notStored")}</p>
      )}
    </div>
  );
}
