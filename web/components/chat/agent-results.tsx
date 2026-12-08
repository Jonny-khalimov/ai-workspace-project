"use client";

import { Download, FileText, GitCompare } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { AnswerMarkdown } from "@/components/chat/answer-markdown";
import { CitationChip, citationHref } from "@/components/chat/citation-chip";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { type Artifact, downloadReport } from "@/lib/agent";
import { errorMessage } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { useWorkspace } from "@/lib/workspace";

type ReportArtifact = Extract<Artifact, { kind: "report" }>;
type CompareArtifact = Extract<Artifact, { kind: "compare" }>;

/** A 보고서 draft: rendered Markdown with its own citations, and a Word download. */
export function ReportCard({ report }: { report: ReportArtifact }) {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const byNumber = new Map(report.citations.map((c) => [c.n, c]));

  async function download() {
    setBusy(true);
    try {
      await downloadReport(report.report_id);
    } catch (err) {
      toast.error(errorMessage(err, t("common.unknownError")));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="flex flex-col gap-3 rounded-xl border bg-card p-4" aria-label={t("agent.report")}>
      <header className="flex items-center gap-2">
        <FileText className="size-4 text-primary" />
        <span className="text-xs font-medium text-muted-foreground">{t("agent.report")}</span>
        <Button size="sm" variant="outline" className="ml-auto" onClick={() => void download()} disabled={busy}>
          <Download />
          {busy ? t("agent.downloading") : t("agent.downloadWord")}
        </Button>
      </header>
      <div className="max-h-[28rem] overflow-y-auto">
        <AnswerMarkdown
          text={report.markdown}
          renderCitation={(n, key) => {
            const c = byNumber.get(n);
            return c ? <CitationChip key={key} citation={c} /> : null;
          }}
        />
      </div>
    </section>
  );
}

const TYPE_VARIANT = { added: "default", removed: "destructive", changed: "secondary" } as const;

/** The article-level change table of compare_documents (조항 | 변경 유형 | 이전 | 이후). */
export function CompareCard({ compare }: { compare: CompareArtifact }) {
  const { t } = useI18n();
  const { withTeam } = useWorkspace();
  return (
    <section className="flex flex-col gap-2 rounded-xl border bg-card p-4" aria-label={t("agent.compare", { a: compare.doc_a.title, b: compare.doc_b.title })}>
      <header className="flex items-center gap-2 text-sm font-semibold">
        <GitCompare className="size-4 text-primary" />
        {t("agent.compare", { a: compare.doc_a.title, b: compare.doc_b.title })}
      </header>
      {compare.changes.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t("agent.noChanges")}</p>
      ) : (
        <div className="overflow-x-auto rounded-lg border">
          <table className="w-full text-xs">
            <thead className="bg-muted">
              <tr>
                {[t("agent.colArticle"), t("agent.colType"), t("agent.colOld"), t("agent.colNew")].map((h) => (
                  <th key={h} className="px-2 py-1.5 text-left font-medium whitespace-nowrap">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {compare.changes.map((c) => (
                <tr key={`${c.type}-${c.label}`} className="border-t align-top">
                  <td className="px-2 py-1.5 font-medium whitespace-nowrap">
                    {c.sources.at(-1) ? (
                      <Link href={withTeam(citationHref(c.sources.at(-1)!))} prefetch={false} className="hover:underline">
                        {c.label}
                      </Link>
                    ) : (
                      c.label
                    )}
                  </td>
                  <td className="px-2 py-1.5">
                    <Badge variant={TYPE_VARIANT[c.type]}>{c.type_label}</Badge>
                  </td>
                  <td className="px-2 py-1.5 text-muted-foreground">{c.old || "-"}</td>
                  <td className="px-2 py-1.5">
                    {c.new || "-"}
                    {c.description && <span className="mt-0.5 block text-muted-foreground">{c.description}</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
