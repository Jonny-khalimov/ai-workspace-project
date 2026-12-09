"use client";

import { ArrowDownRight, ArrowUpRight, Minus } from "lucide-react";
import type { ReactNode } from "react";

import { fmtMs, fmtNumber, fmtPct, fmtUsd } from "@/components/admin/format";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import type { Kpis, Overview } from "@/lib/admin-metrics";
import { useI18n } from "@/lib/i18n";
import { cn } from "@/lib/utils";

/** Is "up" good for this KPI? Latency and cost going up is bad news. */
const HIGHER_IS_BETTER: Partial<Record<keyof Kpis, boolean>> = {
  questions: true,
  active_users: true,
  cache_hit_rate: true,
  thumbs_up_rate: true,
  documents: true,
  p95_latency_ms: false,
  cost_per_question_usd: false,
};

function Delta({ value, metric }: { value: number | null | undefined; metric: keyof Kpis }) {
  const { t } = useI18n();
  if (value === null || value === undefined) {
    return <span className="text-xs text-muted-foreground">{t("admin.kpi.noBaseline")}</span>;
  }
  const up = value > 0;
  const flat = Math.abs(value) < 0.005;
  const good = HIGHER_IS_BETTER[metric];
  const tone = flat || good === undefined ? "text-muted-foreground" : up === good ? "text-emerald-700 dark:text-emerald-400" : "text-red-700 dark:text-red-400";
  const Icon = flat ? Minus : up ? ArrowUpRight : ArrowDownRight;
  return (
    <span className={cn("inline-flex items-center gap-0.5 text-xs tabular-nums", tone)} title={t("admin.kpi.vsPrevious")}>
      <Icon className="size-3.5" aria-hidden />
      {up ? "+" : ""}
      {fmtPct(value, Math.abs(value) < 0.1 ? 1 : 0)}
      <span className="sr-only"> {t("admin.kpi.vsPrevious")}</span>
    </span>
  );
}

function Kpi({ label, value, sub, delta }: { label: string; value: ReactNode; sub?: ReactNode; delta?: ReactNode }) {
  return (
    <Card size="sm" className="min-w-0" data-testid="kpi-card">
      <CardContent className="flex flex-col gap-1">
        <p className="text-xs font-medium leading-snug break-keep text-muted-foreground">
          {label}
        </p>
        <p className="text-2xl font-semibold tabular-nums">{value}</p>
        <div className="flex min-h-4 flex-wrap items-center gap-x-2 text-xs text-muted-foreground">
          {delta}
          {sub && <span className="truncate tabular-nums">{sub}</span>}
        </div>
      </CardContent>
    </Card>
  );
}

export function KpiCards({ data, loading }: { data: Overview | null; loading: boolean }) {
  const { t, locale } = useI18n();
  if (loading || !data) {
    return (
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {Array.from({ length: 8 }, (_, i) => (
          <Skeleton key={i} className="h-24" />
        ))}
      </div>
    );
  }
  const k = data.kpis;
  const c = data.change;
  return (
    <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
      <Kpi label={t("admin.kpi.questions")} value={fmtNumber(k.questions, locale)} delta={<Delta value={c.questions} metric="questions" />} />
      <Kpi label={t("admin.kpi.activeUsers")} value={fmtNumber(k.active_users, locale)} delta={<Delta value={c.active_users} metric="active_users" />} />
      <Kpi
        label={t("admin.kpi.p95")}
        value={fmtMs(k.p95_latency_ms)}
        delta={<Delta value={c.p95_latency_ms} metric="p95_latency_ms" />}
        sub={t("admin.kpi.p50", { value: fmtMs(k.p50_latency_ms) })}
      />
      <Kpi
        label={t("admin.kpi.cacheHit")}
        value={fmtPct(k.cache_hit_rate, 1)}
        delta={<Delta value={c.cache_hit_rate} metric="cache_hit_rate" />}
      />
      <Kpi
        label={t("admin.kpi.thumbsUp")}
        value={fmtPct(k.thumbs_up_rate)}
        delta={<Delta value={c.thumbs_up_rate} metric="thumbs_up_rate" />}
        sub={t("admin.kpi.thumbsHint", { up: k.thumbs_up, down: k.thumbs_down })}
      />
      <Kpi
        label={t("admin.kpi.costLabel")}
        value={fmtUsd(k.estimated_cost_usd)}
        delta={<Delta value={c.estimated_cost_usd} metric="estimated_cost_usd" />}
      />
      <Kpi
        label={t("admin.kpi.costPerQuestionTitle")}
        value={fmtUsd(k.cost_per_question_usd)}
        delta={<Delta value={c.cost_per_question_usd} metric="cost_per_question_usd" />}
      />
      <Kpi
        label={t("admin.kpi.documents")}
        value={fmtNumber(k.documents ?? 0, locale)}
        delta={<Delta value={c.documents} metric="documents" />}
        sub={t("admin.kpi.chunks", { n: fmtNumber(k.chunks ?? 0, locale) })}
      />
    </div>
  );
}
