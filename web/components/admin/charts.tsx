"use client";

import { AlertTriangle, CheckCircle2, OctagonAlert, Table2 } from "lucide-react";
import { type ReactNode, useState } from "react";
import { Bar, BarChart, CartesianGrid, Line, LineChart, XAxis, YAxis } from "recharts";

import { fmtMs, fmtNumber, fmtPct, fmtUsd, modelColor, modelSlot, shortDay, slotColor } from "@/components/admin/format";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  type ChartConfig,
  ChartContainer,
  ChartLegend,
  ChartLegendContent,
  ChartTooltip,
  ChartTooltipContent,
} from "@/components/ui/chart";
import { Skeleton } from "@/components/ui/skeleton";
import type { AnswerStatusCounts, Models, Point, Quota, Timeseries } from "@/lib/admin-metrics";
import { type MessageKey, useI18n } from "@/lib/i18n";
import { cn } from "@/lib/utils";

/** Quota levels use the reserved chart status colours (tokens that switch with the theme). */
const QUOTA_TONE = {
  critical: { icon: "text-status-critical", bar: "bg-status-critical" },
  warning: { icon: "text-status-warning", bar: "bg-status-warning" },
  ok: { icon: "text-status-good", bar: "bg-status-good" },
} as const;

/** A card with a title, a loading skeleton, an empty state and a "show table" toggle (the
 * accessible view of every chart: the same numbers as rows). */
export function ChartCard({
  title,
  hint,
  loading,
  empty,
  table,
  children,
  className,
}: {
  title: string;
  hint?: string;
  loading: boolean;
  empty: boolean;
  table?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  const { t } = useI18n();
  const [asTable, setAsTable] = useState(false);
  return (
    <Card className={cn("min-w-0", className)}>
      <CardHeader className="flex flex-row items-start justify-between gap-2">
        <div className="min-w-0">
          <CardTitle className="text-base">{title}</CardTitle>
          {hint && <CardDescription className="mt-1">{hint}</CardDescription>}
        </div>
        {table && !loading && !empty && (
          <Button variant="ghost" size="sm" onClick={() => setAsTable((v) => !v)} aria-pressed={asTable}>
            <Table2 />
            <span className="hidden sm:inline">{asTable ? t("admin.showChart") : t("admin.showTable")}</span>
          </Button>
        )}
      </CardHeader>
      <CardContent>
        {loading ? (
          <Skeleton className="h-56 w-full" />
        ) : empty ? (
          <p className="flex h-40 items-center justify-center text-sm text-muted-foreground">{t("admin.empty")}</p>
        ) : asTable && table ? (
          <div className="max-h-72 overflow-auto">{table}</div>
        ) : (
          children
        )}
      </CardContent>
    </Card>
  );
}

export function PointsTable({ points, columns }: { points: Point[]; columns: { key: string; label: string; format: (v: number) => string }[] }) {
  const { t } = useI18n();
  return (
    <table className="w-full text-sm">
      <thead className="sticky top-0 bg-card text-left text-muted-foreground">
        <tr>
          <th className="py-1 pr-3 font-medium">{t("admin.day")}</th>
          {columns.map((c) => (
            <th key={c.key} className="py-1 pr-3 text-right font-medium">
              {c.label}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {points.map((p) => (
          <tr key={p.day} className="border-t">
            <td className="py-1 pr-3 tabular-nums">{p.day}</td>
            {columns.map((c) => (
              <td key={c.key} className="py-1 pr-3 text-right tabular-nums">
                {p[c.key] === null || p[c.key] === undefined ? "-" : c.format(Number(p[c.key]))}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export const axisProps = { tickLine: false, axisLine: false, tickMargin: 8 } as const;
// Stacked segments and adjacent bars are separated by a 2px gap in the card's surface color.
export const barGap = { stroke: "var(--card)", strokeWidth: 2 } as const;

export function QuestionsChart({
  data,
  status,
  loading,
}: {
  data: Timeseries | null;
  status: AnswerStatusCounts | undefined;
  loading: boolean;
}) {
  const { t, locale } = useI18n();
  const points: Point[] = (data?.points ?? []).map((p) => ({
    ...p,
    answered: Number(p.questions ?? 0) - Number(p.not_found ?? 0),
  }));
  const config = {
    answered: { label: t("admin.status.complete"), color: slotColor(1) },
    not_found: { label: t("admin.series.not_found"), color: slotColor(2) },
  } satisfies ChartConfig;
  const total = points.reduce((sum, p) => sum + Number(p.questions ?? 0), 0);
  return (
    <ChartCard
      title={t("admin.charts.questions")}
      loading={loading}
      empty={total === 0}
      table={
        <PointsTable
          points={data?.points ?? []}
          columns={["questions", "not_found", "cache_hits"].map((key) => ({
            key,
            label: t(`admin.series.${key}` as MessageKey),
            format: (v) => fmtNumber(v, locale),
          }))}
        />
      }
    >
      <ChartContainer config={config} className="aspect-auto h-56 w-full">
        <BarChart data={points} accessibilityLayer>
          <CartesianGrid vertical={false} />
          <XAxis dataKey="day" tickFormatter={shortDay} {...axisProps} minTickGap={16} />
          <YAxis {...axisProps} width={32} allowDecimals={false} />
          <ChartTooltip content={<ChartTooltipContent labelFormatter={(v) => String(v)} />} />
          <ChartLegend content={<ChartLegendContent />} />
          <Bar dataKey="answered" stackId="q" fill="var(--color-answered)" {...barGap} />
          <Bar dataKey="not_found" stackId="q" fill="var(--color-not_found)" radius={[4, 4, 0, 0]} {...barGap} />
        </BarChart>
      </ChartContainer>
      {status && <StatusBar status={status} />}
    </ChartCard>
  );
}

/** Answer statuses as one segmented bar with labels (identity never by color alone). */
function StatusBar({ status }: { status: AnswerStatusCounts }) {
  const { t, locale } = useI18n();
  const total = status.complete + status.not_found + status.stopped + status.error;
  if (!total) return null;
  const parts = (["complete", "not_found", "stopped", "error"] as const).map((key, i) => ({
    key,
    value: status[key],
    color: slotColor(i + 1),
  }));
  return (
    <div className="mt-4">
      <p className="mb-1.5 text-xs font-medium text-muted-foreground">{t("admin.charts.status")}</p>
      <div className="flex h-2.5 w-full gap-0.5 overflow-hidden rounded-full">
        {parts
          .filter((p) => p.value > 0)
          .map((p) => (
            <div key={p.key} style={{ width: `${(p.value / total) * 100}%`, background: p.color }} title={`${t(`admin.status.${p.key}`)}: ${p.value}`} />
          ))}
      </div>
      <ul className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs">
        {parts.map((p) => (
          <li key={p.key} className="flex items-center gap-1.5">
            <span className="size-2 rounded-full" style={{ background: p.color }} aria-hidden />
            {t(`admin.status.${p.key}`)} <span className="tabular-nums text-muted-foreground">{fmtNumber(p.value, locale)} ({fmtPct(p.value / total)})</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function LatencyChart({ data, loading }: { data: Timeseries | null; loading: boolean }) {
  const { t } = useI18n();
  const points = data?.points ?? [];
  const config = {
    p50_ms: { label: "p50", color: slotColor(1) },
    p95_ms: { label: "p95", color: slotColor(2) },
  } satisfies ChartConfig;
  return (
    <ChartCard
      title={t("admin.charts.latency")}
      hint={t("admin.charts.latencyHint")}
      loading={loading}
      empty={!points.some((p) => p.p50_ms !== null)}
      table={<PointsTable points={points} columns={[{ key: "p50_ms", label: "p50", format: fmtMs }, { key: "p95_ms", label: "p95", format: fmtMs }]} />}
    >
      <ChartContainer config={config} className="aspect-auto h-56 w-full">
        <LineChart data={points} accessibilityLayer>
          <CartesianGrid vertical={false} />
          <XAxis dataKey="day" tickFormatter={shortDay} {...axisProps} minTickGap={16} />
          <YAxis {...axisProps} width={40} tickFormatter={(v: number) => fmtMs(v)} />
          <ChartTooltip content={<ChartTooltipContent formatter={(value, name) => <TooltipRow name={String(name)} value={fmtMs(Number(value))} color={config[name as keyof typeof config]?.color} />} />} />
          <ChartLegend content={<ChartLegendContent />} />
          <Line dataKey="p50_ms" type="monotone" stroke="var(--color-p50_ms)" strokeWidth={2} dot={false} connectNulls />
          <Line dataKey="p95_ms" type="monotone" stroke="var(--color-p95_ms)" strokeWidth={2} dot={false} connectNulls />
        </LineChart>
      </ChartContainer>
    </ChartCard>
  );
}

function TooltipRow({ name, value, color }: { name: string; value: string; color?: string }) {
  return (
    <div className="flex w-full items-center gap-2">
      <span className="size-2.5 shrink-0 rounded-xs" style={{ background: color }} aria-hidden />
      <span className="text-muted-foreground">{name}</span>
      <span className="ml-auto font-mono font-medium tabular-nums">{value}</span>
    </div>
  );
}

/** Series keys must be CSS-safe (model ids contain "/" and "."), so each model maps to its slot key. */
function bySlot(data: Timeseries | null): { points: Point[]; config: ChartConfig; keys: string[] } {
  const config: ChartConfig = {};
  const keys: string[] = [];
  for (const model of data?.series ?? []) {
    const key = `s${modelSlot(model)}`;
    if (!config[key]) {
      config[key] = { label: modelSlot(model) === 8 ? "Other" : model, color: modelColor(model) };
      keys.push(key);
    }
  }
  keys.sort();
  const points = (data?.points ?? []).map((p) => {
    const row: Point = { day: p.day };
    for (const model of data?.series ?? []) {
      const key = `s${modelSlot(model)}`;
      row[key] = Number(row[key] ?? 0) + Number(p[model] ?? 0);
    }
    return row;
  });
  return { points, config, keys };
}

export function CostChart({ data, loading }: { data: Timeseries | null; loading: boolean }) {
  const { t } = useI18n();
  const { points, config, keys } = bySlot(data);
  const total = points.reduce((sum, p) => sum + keys.reduce((s, k) => s + Number(p[k] ?? 0), 0), 0);
  return (
    <ChartCard
      title={t("admin.charts.cost")}
      hint={t("admin.kpi.costLabel")}
      loading={loading}
      empty={total === 0}
      table={<PointsTable points={points} columns={keys.map((k) => ({ key: k, label: String(config[k].label), format: fmtUsd }))} />}
    >
      <ChartContainer config={config} className="aspect-auto h-56 w-full">
        <BarChart data={points} accessibilityLayer>
          <CartesianGrid vertical={false} />
          <XAxis dataKey="day" tickFormatter={shortDay} {...axisProps} minTickGap={16} />
          <YAxis {...axisProps} width={48} tickFormatter={(v: number) => fmtUsd(v)} />
          <ChartTooltip
            content={
              <ChartTooltipContent
                formatter={(value, name) => <TooltipRow name={String(config[String(name)]?.label ?? name)} value={fmtUsd(Number(value))} color={config[String(name)]?.color} />}
              />
            }
          />
          <ChartLegend content={<ChartLegendContent className="flex-wrap" />} />
          {keys.map((k, i) => (
            <Bar key={k} dataKey={k} stackId="cost" fill={`var(--color-${k})`} radius={i === keys.length - 1 ? [4, 4, 0, 0] : 0} {...barGap} />
          ))}
        </BarChart>
      </ChartContainer>
    </ChartCard>
  );
}

const ERROR_TYPES = ["rate_limited", "timeout", "error", "answer_error"] as const;

export function ErrorsChart({ data, loading }: { data: Timeseries | null; loading: boolean }) {
  const { t, locale } = useI18n();
  const points = data?.points ?? [];
  const config = Object.fromEntries(
    ERROR_TYPES.map((key, i) => [key, { label: t(`admin.series.${key}`), color: slotColor(i + 1) }]),
  ) satisfies ChartConfig;
  const total = points.reduce((sum, p) => sum + ERROR_TYPES.reduce((s, k) => s + Number(p[k] ?? 0), 0), 0);
  return (
    <ChartCard
      title={t("admin.charts.errors")}
      loading={loading}
      empty={total === 0}
      table={<PointsTable points={points} columns={ERROR_TYPES.map((k) => ({ key: k, label: t(`admin.series.${k}`), format: (v) => fmtNumber(v, locale) }))} />}
    >
      <ChartContainer config={config} className="aspect-auto h-56 w-full">
        <BarChart data={points} accessibilityLayer>
          <CartesianGrid vertical={false} />
          <XAxis dataKey="day" tickFormatter={shortDay} {...axisProps} minTickGap={16} />
          <YAxis {...axisProps} width={32} allowDecimals={false} />
          <ChartTooltip content={<ChartTooltipContent />} />
          <ChartLegend content={<ChartLegendContent className="flex-wrap" />} />
          {ERROR_TYPES.map((k, i) => (
            <Bar key={k} dataKey={k} stackId="e" fill={`var(--color-${k})`} radius={i === ERROR_TYPES.length - 1 ? [4, 4, 0, 0] : 0} {...barGap} />
          ))}
        </BarChart>
      </ChartContainer>
    </ChartCard>
  );
}

/** Usage share per model as labelled horizontal bars (HTML: the model names are long). */
export function ModelShare({ data, loading }: { data: Models | null; loading: boolean }) {
  const { t, locale } = useI18n();
  const rows = (data?.models ?? []).filter((m) => m.ok > 0 || m.attempts > 0);
  return (
    <ChartCard
      title={t("admin.charts.models")}
      hint={data ? t("admin.charts.modelsHint", { fallback: fmtPct(data.fallback_rate, 1), error: fmtPct(data.error_rate, 1) }) : undefined}
      loading={loading}
      empty={rows.length === 0}
    >
      <ul className="flex flex-col gap-3">
        {rows.map((m) => (
          <li key={`${m.provider}:${m.model}`} className="text-sm" title={`${m.provider}:${m.model}`}>
            <div className="flex items-baseline justify-between gap-2">
              <span className="flex min-w-0 items-center gap-2">
                <span className="size-2.5 shrink-0 rounded-xs" style={{ background: modelColor(m.model) }} aria-hidden />
                <span className="truncate font-medium">{m.model}</span>
              </span>
              <span className="shrink-0 tabular-nums">{fmtPct(m.share, 1)}</span>
            </div>
            <div className="mt-1 h-2 w-full rounded-full bg-muted">
              <div className="h-2 rounded-full" style={{ width: `${Math.max(1, (m.share ?? 0) * 100)}%`, background: modelColor(m.model) }} />
            </div>
            <p className="mt-1 text-xs text-muted-foreground tabular-nums">
              {t("admin.charts.calls", { n: fmtNumber(m.ok, locale) })} · {t("admin.charts.avgLatency", { value: fmtMs(m.avg_latency_ms) })} ·
              {" "}fallback {fmtPct(m.fallback_rate, 1)} · error {fmtPct(m.error_rate, 1)} · {fmtUsd(m.cost_usd)}
            </p>
          </li>
        ))}
      </ul>
    </ChartCard>
  );
}

/** Today's quota per model. Status colors (reserved) always come with an icon and a label. */
export function QuotaGauges({ data, loading }: { data: Quota | null; loading: boolean }) {
  const { t, locale } = useI18n();
  const rows = data?.models ?? [];
  return (
    <ChartCard
      title={t("admin.charts.quota")}
      hint={data ? t("admin.charts.quotaHint", { cap: Math.round(data.cap_ratio * 100) }) : undefined}
      loading={loading}
      empty={rows.length === 0}
    >
      <ul className="flex flex-col gap-3">
        {rows.map((q) => {
          const ratio = q.ratio ?? 0;
          const level = ratio >= (data?.warning_ratio ?? 0.9) ? "critical" : ratio >= 0.8 ? "warning" : "ok";
          const tone = QUOTA_TONE[level];
          const Icon = level === "critical" ? OctagonAlert : level === "warning" ? AlertTriangle : CheckCircle2;
          const label = t(level === "critical" ? "admin.charts.quotaCritical" : level === "warning" ? "admin.charts.quotaWarning" : "admin.charts.quotaOk");
          return (
            <li key={`${q.provider}:${q.model}`} className="text-sm">
              <div className="flex items-baseline justify-between gap-2">
                <span className="truncate font-medium" title={`${q.provider}:${q.model}`}>{q.model}</span>
                <span className="flex shrink-0 items-center gap-1 text-xs">
                  <Icon className={cn("size-3.5", tone.icon)} aria-hidden />
                  {label} <span className="tabular-nums">{q.ratio === null ? "-" : fmtPct(ratio)}</span>
                </span>
              </div>
              <div className="mt-1 h-2 w-full rounded-full bg-muted" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(ratio * 100)} aria-label={q.model}>
                {/* Width is data, so it stays inline; the colour is a token class. */}
                <div className={cn("h-2 rounded-full", tone.bar)} style={{ width: `${Math.min(100, ratio * 100)}%` }} />
              </div>
              <p className="mt-1 text-xs text-muted-foreground tabular-nums">
                {[
                  q.requests_per_day && t("admin.charts.requests", { used: fmtNumber(q.requests, locale), limit: fmtNumber(q.requests_per_day, locale) }),
                  q.tokens_per_day && t("admin.charts.tokens", { used: fmtNumber(q.tokens, locale), limit: fmtNumber(q.tokens_per_day, locale) }),
                  q.audio_seconds_per_day &&
                    t("admin.charts.audioMinutes", { used: fmtNumber(Math.round(q.audio_seconds / 60), locale), limit: fmtNumber(Math.round(q.audio_seconds_per_day / 60), locale) }),
                ]
                  .filter(Boolean)
                  .join(" · ") || t("admin.charts.noLimit")}
                {" · "}
                {t("admin.charts.resetDay", { day: q.day })}
              </p>
            </li>
          );
        })}
      </ul>
    </ChartCard>
  );
}
