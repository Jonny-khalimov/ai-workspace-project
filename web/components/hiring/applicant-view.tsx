"use client";

import { ArrowLeft, Download, Eye, Loader2, Trash2 } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { ErrorState } from "@/components/error-state";
import { MatchSection } from "@/components/career/match-section";
import { PortfolioSection } from "@/components/career/portfolio-section";
import { QuestionsSection } from "@/components/career/questions-section";
import { ResumeLines } from "@/components/career/resume-lines";
import { ConfirmButton } from "@/components/hiring/confirm-button";
import { HumanBanner } from "@/components/hiring/gate";
import { PageHeader } from "@/components/shell/page-header";
import { RowsSkeleton } from "@/components/shell/skeletons";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { type Applicant, deleteApplicant, exportApplicant, getApplicant, hiringError, type Identity, listApplicants, revealApplicant } from "@/lib/hiring";
import { useI18n } from "@/lib/i18n";
import { pick, type Text } from "@/lib/public-page";
import { useWorkspace } from "@/lib/workspace";

const POLL_MS = 2500;

/** One applicant, blind: a number instead of a name. The interview questions are always last. */
export function ApplicantView() {
  const { t, locale } = useI18n();
  const { withTeam } = useWorkspace();
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [applicant, setApplicant] = useState<Applicant | null>(null);
  const [identity, setIdentity] = useState<Identity | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<"pdf" | "docx" | null>(null);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let stale = false;
    getApplicant(id).then(
      (next) => {
        if (stale) return;
        setApplicant(next);
        setError(null);
      },
      (err: unknown) => !stale && setError(hiringError(err, t)),
    );
    return () => {
      stale = true;
    };
  }, [id, version, t]);

  // Next keeps a left page in memory. Back to blind mode, so that every look at a name is logged.
  useEffect(() => () => setIdentity(null), [id]);

  // Opening an applicant writes a "viewed" line into the audit log, so the page waits by looking at
  // the ranking and loads the applicant again only once, when the work is done.
  const openingId = applicant?.status === "processing" ? applicant.opening_id : null;
  useEffect(() => {
    if (!openingId) return;
    const timer = setInterval(() => {
      listApplicants(openingId).then(
        (rows) => rows.find((r) => r.id === id)?.status !== "processing" && setVersion((n) => n + 1),
        () => undefined,
      );
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [openingId, id]);

  async function download(format: "pdf" | "docx") {
    if (!applicant) return;
    setBusy(format);
    try {
      await exportApplicant(applicant, format, locale);
    } catch (err) {
      toast.error(hiringError(err, t));
    } finally {
      setBusy(null);
    }
  }

  if (!applicant) {
    return (
      <div className="mx-auto flex w-full max-w-4xl flex-col gap-5 p-4 sm:p-8">
        {error ? <ErrorState message={error} onRetry={() => setVersion((n) => n + 1)} /> : <RowsSkeleton rows={6} />}
      </div>
    );
  }

  const openingHref = withTeam(`/workspace/hiring/${applicant.opening_id}`);
  const { summary } = applicant;
  return (
    <div className="mx-auto flex w-full max-w-4xl flex-col gap-5 p-4 sm:p-8" data-testid="applicant" data-status={applicant.status}>
      <Link href={openingHref} className="flex w-fit items-center gap-1 text-sm text-muted-foreground hover:underline">
        <ArrowLeft className="size-4" aria-hidden /> {applicant.opening_title}
      </Link>
      <PageHeader
        title={t("hiring.applicant", { n: applicant.number })}
        subtitle={t("hiring.blind")}
        actions={
          <div className="flex flex-wrap gap-2">
            {(["pdf", "docx"] as const).map((format) => (
              <Button key={format} variant="outline" disabled={busy !== null || applicant.status === "processing"} onClick={() => void download(format)} data-testid={`applicant-${format}`}>
                {busy === format ? <Loader2 className="animate-spin" /> : <Download />} {format.toUpperCase()}
              </Button>
            ))}
            {!identity && (
              <ConfirmButton
                icon={Eye}
                label={t("hiring.reveal")}
                title={t("hiring.revealTitle")}
                body={t("hiring.revealBody")}
                testId="reveal"
                onConfirm={async () => setIdentity(await revealApplicant(id))}
              />
            )}
            <ConfirmButton
              icon={Trash2}
              label={t("common.delete")}
              title={t("hiring.deleteApplicantTitle", { n: applicant.number })}
              body={t("hiring.deleteApplicantBody")}
              destructive
              testId="delete-applicant"
              onConfirm={async () => {
                await deleteApplicant(id);
                router.push(openingHref);
              }}
            />
          </div>
        }
      />
      <HumanBanner text={pick(applicant.banner, locale)} />
      <p className="text-xs text-muted-foreground" data-testid="ai-label">
        {pick(applicant.ai_label, locale)}
      </p>

      {identity && (
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 rounded-xl border p-4 text-sm" data-testid="identity">
          {([
            ["name", identity.full_name ? [identity.full_name] : []],
            ["emails", identity.emails],
            ["phones", identity.phones],
            ["links", identity.links],
          ] as const).map(([key, values]) => (
            <div key={key} className="contents">
              <dt className="text-muted-foreground">{t(`hiring.identity.${key}`)}</dt>
              <dd className="break-all">{values.join(", ") || "-"}</dd>
            </div>
          ))}
        </dl>
      )}
      {applicant.injection_flagged && <p className="rounded-lg border p-3 text-sm">{t("hiring.injection")}</p>}
      {applicant.status === "processing" && (
        <p className="flex items-center gap-2 rounded-lg border p-3 text-sm" role="status">
          <Loader2 className="size-4 animate-spin" aria-hidden /> {t("hiring.waiting")}
        </p>
      )}
      {applicant.status === "failed" && <p className="rounded-lg border border-destructive/40 p-3 text-sm text-destructive">{t("hiring.failed")}</p>}

      {summary && (
        <Card data-testid="applicant-summary">
          <CardHeader>
            <CardTitle>
              <h2 className="text-lg">{t("hiring.summary.title")}</h2>
            </CardTitle>
            {!summary.by_ai && <CardDescription>{t("hiring.summary.noAi")}</CardDescription>}
          </CardHeader>
          <CardContent className="flex flex-col gap-4 leading-relaxed">
            <p className="break-words">{pick(summary.summary, locale)}</p>
            <div className="grid gap-4 sm:grid-cols-2">
              <Texts title={t("hiring.summary.strengths")} items={summary.strengths} />
              <Texts title={t("hiring.summary.gaps")} items={summary.gaps} />
            </div>
          </CardContent>
        </Card>
      )}
      <MatchSection match={applicant.match} />
      <ResumeLines lines={applicant.lines} removed={applicant.removed} />
      {applicant.portfolio && <PortfolioSection review={applicant.portfolio} />}
      {/* Always last. */}
      {applicant.questions && <QuestionsSection questions={applicant.questions} view="hiring" />}
    </div>
  );
}

function Texts({ title, items }: { title: string; items: Text[] }) {
  const { locale } = useI18n();
  if (!items.length) return null;
  return (
    <div>
      <h3 className="font-semibold">{title}</h3>
      <ul className="mt-1 flex list-disc flex-col gap-1 pl-5 text-sm">
        {items.map((item) => (
          <li key={item.ko} className="break-words">
            {pick(item, locale)}
          </li>
        ))}
      </ul>
    </div>
  );
}
