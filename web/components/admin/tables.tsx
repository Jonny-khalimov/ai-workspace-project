"use client";

import { ChevronDown, ChevronRight, Upload } from "lucide-react";
import Link from "next/link";
import { Fragment, type ReactNode, useState } from "react";

import { fmtMs, fmtNumber, fmtUsd } from "@/components/admin/format";
import { RowsSkeleton } from "@/components/shell/skeletons";
import { Badge } from "@/components/ui/badge";
import { buttonVariants } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import type { DocumentProblem, FeedbackItem, SecurityEvent, SlowItem, Unanswered } from "@/lib/admin-metrics";
import { formatDateTime, type MessageKey, useI18n } from "@/lib/i18n";
import { cn } from "@/lib/utils";

function Section({
  title,
  hint,
  loading,
  emptyText,
  isEmpty,
  children,
}: {
  title: string;
  hint?: string;
  loading: boolean;
  emptyText: string;
  isEmpty: boolean;
  children: ReactNode;
}) {
  return (
    <Card className="min-w-0">
      <CardHeader>
        <CardTitle className="text-base">{title}</CardTitle>
        {hint && <CardDescription>{hint}</CardDescription>}
      </CardHeader>
      <CardContent>
        {loading ? (
          <RowsSkeleton rows={4} />
        ) : isEmpty ? (
          <p className="py-6 text-center text-sm text-muted-foreground">{emptyText}</p>
        ) : (
          <div className="overflow-x-auto">{children}</div>
        )}
      </CardContent>
    </Card>
  );
}

const th = "py-2 pr-3 text-left text-xs font-medium text-muted-foreground whitespace-nowrap";
const td = "py-2 pr-3 align-top";

export function UnansweredTable({ data, loading }: { data: Unanswered | null; loading: boolean }) {
  const { t, locale } = useI18n();
  const groups = data?.groups ?? [];
  return (
    <Section title={t("admin.tables.unanswered")} hint={t("admin.tables.unansweredHint")} loading={loading} isEmpty={!groups.length} emptyText={t("admin.noUnanswered")}>
      <table className="w-full min-w-[520px] text-sm">
        <thead>
          <tr className="border-b">
            <th className={th}>{t("admin.tables.question")}</th>
            <th className={cn(th, "text-right")}>{t("admin.tables.count")}</th>
            <th className={th}>{t("admin.tables.lastAsked")}</th>
            <th className={th} />
          </tr>
        </thead>
        <tbody>
          {groups.map((g) => (
            <tr key={`${g.question}-${g.last_asked}`} className="border-b last:border-0">
              <td className={td}>
                <p className="font-medium">{g.question}</p>
                {g.examples.length > 0 && (
                  <p className="mt-0.5 text-xs text-muted-foreground">{t("admin.tables.alsoAsked", { list: g.examples.join(" · ") })}</p>
                )}
              </td>
              <td className={cn(td, "text-right tabular-nums")}>{fmtNumber(g.count, locale)}</td>
              <td className={cn(td, "whitespace-nowrap text-muted-foreground")}>{formatDateTime(g.last_asked, locale)}</td>
              <td className={cn(td, "text-right")}>
                <Link
                  href="/workspace/documents"
                  className={buttonVariants({ variant: "outline", size: "sm" })}
                  title={t("admin.tables.uploadTitle", { topic: g.question })}
                >
                  <Upload />
                  {t("admin.tables.upload")}
                </Link>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Section>
  );
}

export function FeedbackTable({ items, loading }: { items: FeedbackItem[]; loading: boolean }) {
  const { t, locale } = useI18n();
  return (
    <Section title={t("admin.tables.feedback")} loading={loading} isEmpty={!items.length} emptyText={t("admin.noFeedback")}>
      <table className="w-full min-w-[640px] text-sm">
        <thead>
          <tr className="border-b">
            <th className={th}>{t("admin.tables.question")}</th>
            <th className={th}>{t("admin.tables.answer")}</th>
            <th className={th}>{t("admin.tables.comment")}</th>
            <th className={th}>{t("admin.tables.model")}</th>
            <th className={th}>{t("admin.tables.date")}</th>
          </tr>
        </thead>
        <tbody>
          {items.map((f) => (
            <tr key={f.message_id} className="border-b last:border-0">
              <td className={cn(td, "max-w-56 font-medium")}>{f.question || "-"}</td>
              <td className={cn(td, "max-w-72 text-muted-foreground")}>
                <span className="line-clamp-3">{f.answer}</span>
              </td>
              <td className={cn(td, "max-w-48")}>{f.comment ?? <span className="text-muted-foreground">-</span>}</td>
              <td className={cn(td, "whitespace-nowrap text-xs")}>{f.model ?? "-"}</td>
              <td className={cn(td, "whitespace-nowrap text-muted-foreground")}>{formatDateTime(f.created_at, locale)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Section>
  );
}

const STAGE_ORDER = [
  "understand", "cache_lookup", "search_rewrite", "search_embed", "search_keyword", "search_vector",
  "search_fusion", "search_rerank", "first_token", "generate", "total",
];

const stageIndex = (key: string) => (STAGE_ORDER.includes(key) ? STAGE_ORDER.indexOf(key) : STAGE_ORDER.length);

function stageLabel(t: (k: MessageKey) => string, key: string): string {
  return STAGE_ORDER.includes(key) ? t(`admin.stages.${key}` as MessageKey) : key;
}

export function SlowTable({ items, loading }: { items: SlowItem[]; loading: boolean }) {
  const { t, locale } = useI18n();
  const [open, setOpen] = useState<string | null>(null);
  return (
    <Section title={t("admin.tables.slow")} loading={loading} isEmpty={!items.length} emptyText={t("admin.noSlow")}>
      <table className="w-full min-w-[560px] text-sm">
        <thead>
          <tr className="border-b">
            <th className={th} />
            <th className={th}>{t("admin.tables.question")}</th>
            <th className={cn(th, "text-right")}>{t("admin.tables.latency")}</th>
            <th className={th}>{t("admin.tables.model")}</th>
            <th className={th}>{t("admin.tables.date")}</th>
          </tr>
        </thead>
        <tbody>
          {items.map((s) => {
            const expanded = open === s.message_id;
            const stages = Object.entries(s.timings_ms)
              .filter(([k]) => !k.endsWith("total")) // "total" / "search_total" are sums, not stages
              .sort(([a], [b]) => stageIndex(a) - stageIndex(b));
            const max = Math.max(1, ...stages.map(([, v]) => v));
            return (
              <Fragment key={s.message_id}>
                <tr className="border-b">
                  <td className={cn(td, "w-8")}>
                    <button
                      type="button"
                      className="rounded p-0.5 hover:bg-muted"
                      onClick={() => setOpen(expanded ? null : s.message_id)}
                      aria-expanded={expanded}
                      aria-label={expanded ? t("admin.tables.hideDetails") : t("admin.tables.details")}
                    >
                      {expanded ? <ChevronDown className="size-4" /> : <ChevronRight className="size-4" />}
                    </button>
                  </td>
                  <td className={cn(td, "max-w-72")}>
                    <span className="font-medium">{s.question || "-"}</span>
                    {s.cache_hit && <Badge variant="secondary" className="ml-2">{t("admin.tables.cached")}</Badge>}
                    {s.status !== "complete" && <Badge variant="outline" className="ml-2">{t(`admin.status.${s.status}` as MessageKey)}</Badge>}
                  </td>
                  <td className={cn(td, "text-right font-medium tabular-nums")}>{fmtMs(s.latency_ms)}</td>
                  <td className={cn(td, "whitespace-nowrap text-xs")}>{s.model ?? "-"}</td>
                  <td className={cn(td, "whitespace-nowrap text-muted-foreground")}>{formatDateTime(s.created_at, locale)}</td>
                </tr>
                {expanded && (
                  <tr className="border-b bg-muted/30">
                    <td />
                    <td colSpan={4} className="py-3 pr-3">
                      <div className="grid gap-4 lg:grid-cols-2">
                        <div>
                          <p className="mb-2 text-xs font-medium text-muted-foreground">{t("admin.tables.stages")}</p>
                          <ul className="flex flex-col gap-1.5">
                            {stages.map(([name, ms]) => (
                              <li key={name} className="grid grid-cols-[8rem_1fr_3.5rem] items-center gap-2 text-xs">
                                <span className="truncate">{stageLabel(t, name)}</span>
                                <span className="h-2 rounded-full bg-muted">
                                  <span className="block h-2 rounded-full" style={{ width: `${(ms / max) * 100}%`, background: "var(--series-1)" }} />
                                </span>
                                <span className="text-right tabular-nums">{fmtMs(ms)}</span>
                              </li>
                            ))}
                          </ul>
                        </div>
                        <div>
                          <p className="mb-2 text-xs font-medium text-muted-foreground">
                            {t("admin.tables.llmCalls")} · {fmtUsd(s.cost_usd)}
                          </p>
                          {s.llm_calls.length === 0 ? (
                            <p className="text-xs text-muted-foreground">-</p>
                          ) : (
                            <table className="w-full text-xs">
                              <tbody>
                                {s.llm_calls.map((c, i) => (
                                  <tr key={i}>
                                    <td className="py-0.5 pr-2">{c.task}</td>
                                    <td className="py-0.5 pr-2 break-all">{c.model}</td>
                                    <td className="py-0.5 pr-2">
                                      <span className={c.status === "ok" ? "" : "font-medium text-red-700 dark:text-red-400"}>{c.status}</span>
                                      {c.fallback_used && " ↪"}
                                    </td>
                                    <td className="py-0.5 pr-2 text-right tabular-nums">{fmtMs(c.latency_ms)}</td>
                                    <td className="py-0.5 text-right tabular-nums">{fmtUsd(c.cost_usd)}</td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          )}
                        </div>
                      </div>
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </Section>
  );
}

export function DocumentHealthTable({ items, loading }: { items: DocumentProblem[]; loading: boolean }) {
  const { t, locale } = useI18n();
  return (
    <Section title={t("admin.tables.documents")} hint={t("admin.tables.documentsHint")} loading={loading} isEmpty={!items.length} emptyText={t("admin.noDocuments")}>
      <table className="w-full min-w-[480px] text-sm">
        <thead>
          <tr className="border-b">
            <th className={th}>{t("admin.tables.document")}</th>
            <th className={th}>{t("admin.tables.problem")}</th>
            <th className={th}>{t("admin.tables.date")}</th>
          </tr>
        </thead>
        <tbody>
          {items.map((d) => (
            <tr key={d.id} className="border-b last:border-0">
              <td className={td}>
                <Link href={`/workspace/documents/${d.id}`} className="font-medium hover:underline">
                  {d.title}
                </Link>
                {d.error_message && <p className="mt-0.5 text-xs text-muted-foreground">{d.error_message}</p>}
              </td>
              <td className={td}>
                <div className="flex flex-wrap gap-1">
                  {d.problems.map((p) => (
                    <Badge key={p} variant={p === "failed" || p === "injection_flagged" ? "destructive" : "secondary"}>
                      {t(`admin.problems.${p}` as MessageKey)}
                      {p === "injection_flagged" ? ` (${d.injection_flagged_chunks})` : ""}
                    </Badge>
                  ))}
                </div>
              </td>
              <td className={cn(td, "whitespace-nowrap text-muted-foreground")}>{formatDateTime(d.updated_at, locale)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Section>
  );
}

export function SecurityEventsTable({ items, loading }: { items: SecurityEvent[]; loading: boolean }) {
  const { t, locale } = useI18n();
  return (
    <Section title={t("admin.tables.security")} loading={loading} isEmpty={!items.length} emptyText={t("admin.noSecurity")}>
      <table className="w-full min-w-[480px] text-sm">
        <thead>
          <tr className="border-b">
            <th className={th}>{t("admin.tables.type")}</th>
            <th className={th}>{t("admin.tables.severity")}</th>
            <th className={th}>{t("admin.tables.date")}</th>
          </tr>
        </thead>
        <tbody>
          {items.map((e) => (
            <tr key={e.id} className="border-b last:border-0">
              <td className={cn(td, "font-mono text-xs")}>{e.type}</td>
              <td className={td}>
                <Badge variant={e.severity === "critical" ? "destructive" : e.severity === "warning" ? "outline" : "secondary"}>
                  {t(`admin.severity.${e.severity}`)}
                </Badge>
              </td>
              <td className={cn(td, "whitespace-nowrap text-muted-foreground")}>{formatDateTime(e.created_at, locale)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Section>
  );
}
