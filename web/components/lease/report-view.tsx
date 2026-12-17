"use client";

import { CircleAlert, CircleCheck, CircleHelp, Download, FolderLock, Loader2, OctagonAlert } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useEffect, useState } from "react";
import { toast } from "sonner";

import { AskPanel } from "@/components/lease/ask-panel";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { uploadDocument } from "@/lib/documents";
import { type Locale, useI18n } from "@/lib/i18n";
import { exportReport, leaseError, optionalToken } from "@/lib/lease/api";
import { formatWon } from "@/lib/lease/format";
import { type Check, pick, type Report, type SignedReport, type Status } from "@/lib/lease/types";
import { listTeams } from "@/lib/teams";
import { cn } from "@/lib/utils";

const ORDER: Status[] = ["high", "caution", "unknown", "ok"];

/** Icon + word + color: the level is never shown by color alone. */
const LOOK: Record<Status, { icon: typeof CircleCheck; box: string; text: string }> = {
  high: { icon: OctagonAlert, box: "border-red-300 bg-red-50 dark:border-red-900 dark:bg-red-950/40", text: "text-red-800 dark:text-red-300" },
  caution: { icon: CircleAlert, box: "border-amber-300 bg-amber-50 dark:border-amber-900 dark:bg-amber-950/40", text: "text-amber-900 dark:text-amber-300" },
  unknown: { icon: CircleHelp, box: "border-slate-300 bg-slate-50 dark:border-slate-700 dark:bg-slate-900/40", text: "text-slate-700 dark:text-slate-300" },
  ok: { icon: CircleCheck, box: "border-emerald-300 bg-emerald-50 dark:border-emerald-900 dark:bg-emerald-950/40", text: "text-emerald-800 dark:text-emerald-300" },
};

/** Step 3. Every text of the report has both languages, so switching needs no request. */
export function ReportView({ signed, redacted, children }: { signed: SignedReport; redacted: Blob[]; children: ReactNode }) {
  const { t, locale } = useI18n();
  const { report } = signed;
  const look = LOOK[report.overall];
  const Icon = look.icon;
  return (
    <div className="flex flex-col gap-5" data-testid="lease-report">
      <section className={cn("flex flex-col gap-2 rounded-xl border-2 p-4", look.box)} data-testid="overall" data-status={report.overall}>
        <h2 className={cn("flex items-start gap-2 text-xl font-semibold", look.text)}>
          <Icon className="mt-0.5 size-6 shrink-0" aria-hidden />
          {t(`lease.report.overall.${report.overall}`)}
        </h2>
        <p className="leading-relaxed">{pick(report.summary, locale)}</p>
        <p className="text-xs text-muted-foreground">
          {t("lease.report.rule")} {t(report.by_ai ? "lease.report.byAi" : "lease.report.noAi")}
        </p>
      </section>

      {report.injection_flagged && <p className="rounded-lg border p-3 text-sm">{t("lease.review.injection")}</p>}
      <Downloads signed={signed} redacted={redacted} />

      {ORDER.map((status) => {
        const checks = report.checks.filter((c) => c.status === status);
        if (!checks.length) return null;
        return (
          <section key={status} className="flex flex-col gap-3" data-testid={`group-${status}`}>
            <h3 className={cn("text-base font-semibold", LOOK[status].text)}>
              {t(`lease.report.status.${status}`)} ({checks.length})
            </h3>
            {checks.map((check) => (
              <CheckCard key={check.id} check={check} report={report} />
            ))}
          </section>
        );
      })}

      <Deals report={report} />

      <Card>
        <CardHeader>
          <CardTitle>{t("lease.report.nextSteps")}</CardTitle>
        </CardHeader>
        <CardContent>
          <ol className="flex list-decimal flex-col gap-2 pl-5 leading-relaxed">
            {report.next_steps.map((step) => (
              <li key={step.text.ko}>
                {pick(step.text, locale)} <SourceLinks ids={step.sources} report={report} />
              </li>
            ))}
          </ol>
        </CardContent>
      </Card>

      <AskPanel signed={signed} />

      <details className="rounded-xl border p-4" data-testid="report-facts">
        <summary className="cursor-pointer font-medium">{t("lease.report.facts")}</summary>
        <div className="mt-4">{children}</div>
      </details>
      <p className="text-xs text-muted-foreground">{t("lease.report.reviewed", { date: report.sources_reviewed_on })}</p>
    </div>
  );
}

function SourceLinks({ ids, report }: { ids: string[]; report: Report }) {
  const { locale } = useI18n();
  const sources = report.sources.filter((s) => ids.includes(s.id));
  return (
    <span className="inline-flex flex-wrap gap-x-3 gap-y-1 text-xs">
      {sources.map((s) => (
        <a key={s.id} href={s.url} target="_blank" rel="noreferrer" className="text-muted-foreground underline underline-offset-2">
          {pick(s.title, locale)}
        </a>
      ))}
    </span>
  );
}

function CheckCard({ check, report }: { check: Check; report: Report }) {
  const { t, locale } = useI18n();
  const look = LOOK[check.status];
  const Icon = look.icon;
  const details = (
    <div className="flex flex-col gap-3">
      <div>
        <h5 className="text-xs font-semibold text-muted-foreground">{t("lease.report.why")}</h5>
        <p className="leading-relaxed">{pick(check.why, locale)}</p>
      </div>
      {check.evidence.length > 0 && (
        <div>
          <h5 className="text-xs font-semibold text-muted-foreground">{t("lease.report.evidence")}</h5>
          <ul className="mt-1 flex flex-col gap-1">
            {check.evidence.map((e, i) => (
              <li key={i} className="flex flex-wrap items-baseline gap-x-2">
                <span className="text-muted-foreground">{pick(e.label, locale)}</span>
                <span className="font-medium break-words">{pick(e.value, locale)}</span>
                <Badge variant="outline">
                  {t(`lease.report.source.${e.source}`)}
                  {e.page ? ` · ${t("lease.report.page", { n: e.page })}` : ""}
                </Badge>
              </li>
            ))}
          </ul>
        </div>
      )}
      <SourceLinks ids={check.sources} report={report} />
    </div>
  );
  return (
    <Card data-testid="check" data-check={check.id} data-status={check.status}>
      <CardContent className="flex flex-col gap-3">
        <div className="flex items-start gap-2">
          <Icon className={cn("mt-0.5 size-5 shrink-0", look.text)} aria-hidden />
          <div className="flex min-w-0 flex-col gap-1">
            <h4 className="text-base font-medium">{pick(check.title, locale)}</h4>
            <p className="leading-relaxed">{pick(check.finding, locale)}</p>
          </div>
        </div>
        {check.explanation && <p className="rounded-lg bg-muted p-3 leading-relaxed">{pick(check.explanation, locale)}</p>}
        {check.status !== "ok" && (
          <div>
            <h5 className="text-xs font-semibold text-muted-foreground">{t("lease.report.action")}</h5>
            <p className="leading-relaxed font-medium">{pick(check.action, locale)}</p>
          </div>
        )}
        {check.status === "high" ? (
          details
        ) : (
          <details>
            <summary className="cursor-pointer text-sm text-muted-foreground">
              {t("lease.report.why")} · {t("lease.report.evidence")}
            </summary>
            <div className="mt-3">{details}</div>
          </details>
        )}
      </CardContent>
    </Card>
  );
}

function Deals({ report }: { report: Report }) {
  const { t, locale } = useI18n();
  const { valuation: v } = report;
  if (!v.comparables.length || v.estimated_value === null) return null; // the price check says why
  return (
    <Card data-testid="deals">
      <CardHeader>
        <CardTitle>{t("lease.report.deals")}</CardTitle>
        <CardDescription>
          {t("lease.report.dealsHint", { months: v.months, n: v.deals_used, value: formatWon(v.estimated_value, locale) })}
          <br />
          {t(v.basis === "same_building" ? "lease.report.sameBuilding" : "lease.report.nearby")}
          {v.incomplete && ` · ${t("lease.report.incomplete")}`}
        </CardDescription>
      </CardHeader>
      <CardContent className="overflow-x-auto">
        <table className="w-full text-sm whitespace-nowrap">
          <thead className="text-left text-muted-foreground">
            <tr>
              {(["date", "name", "area", "floor", "price"] as const).map((key) => (
                <th key={key} className={cn("py-1 pr-4 font-medium", key === "price" && "pr-0 text-right")}>
                  {t(`lease.report.${key}`)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {v.comparables.map((c, i) => (
              <tr key={i} className="border-t">
                <td className="py-1.5 pr-4 tabular-nums">{c.deal_date}</td>
                <td className="py-1.5 pr-4">
                  {c.name ?? "-"} <span className="text-muted-foreground">{[c.dong, c.jibun].filter(Boolean).join(" ")}</span>
                </td>
                <td className="py-1.5 pr-4 tabular-nums">{c.area_m2} m²</td>
                <td className="py-1.5 pr-4 tabular-nums">{c.floor ?? "-"}</td>
                <td className="py-1.5 text-right tabular-nums">
                  {formatWon(c.price, locale)} {c.direct && <Badge variant="outline">{t("lease.report.direct")}</Badge>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </CardContent>
    </Card>
  );
}

function download(file: File) {
  const url = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = url;
  link.download = file.name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

function Downloads({ signed, redacted }: { signed: SignedReport; redacted: Blob[] }) {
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
      toast.error(leaseError(err));
    } finally {
      setBusy(null);
    }
  }

  const get = (format: "pdf" | "docx", language: Locale) => run(format, async () => download(await exportReport(signed, format, language)));

  // The normal private upload of Feature 2, with its own checks and RLS. Nothing is saved without this click.
  const save = () =>
    run("save", async () => {
      const team = (await listTeams()).find((item) => item.is_member);
      if (!team) {
        toast.error(t("lease.report.noTeam"));
        return;
      }
      await uploadDocument(team.id, await exportReport(signed, "pdf", locale, redacted), () => {}, "private");
      setSaved(true);
      toast.success(t("lease.report.saved"));
    });

  const icon = (action: typeof busy, Icon: typeof Download) => (busy === action ? <Loader2 className="animate-spin" /> : <Icon />);
  return (
    <div className="flex flex-col gap-2">
      <div className="grid grid-cols-2 gap-2 sm:flex">
        <Button size="lg" disabled={busy !== null} onClick={() => get("pdf", locale)} data-testid="download-pdf">
          {icon("pdf", Download)} {t("lease.report.download")}
        </Button>
        <Button size="lg" variant="outline" disabled={busy !== null} onClick={() => get("docx", locale)} data-testid="download-docx">
          {icon("docx", Download)} {t("lease.report.downloadDocx")}
        </Button>
        {loggedIn && (
          <Button size="lg" variant="outline" className="col-span-2" disabled={busy !== null || saved} onClick={save} title={t("lease.report.saveHint")} data-testid="lease-save">
            {icon("save", FolderLock)} {t(busy === "save" ? "lease.report.saving" : "lease.report.save")}
          </Button>
        )}
      </div>
      {saved ? (
        <p className="text-sm" role="status" data-testid="lease-saved">
          {t("lease.report.saved")}{" "}
          <Link href="/workspace/documents" className="underline underline-offset-4">
            {t("lease.report.openDocuments")}
          </Link>
        </p>
      ) : (
        <p className="text-xs text-muted-foreground">{t("lease.report.notStored")}</p>
      )}
    </div>
  );
}
