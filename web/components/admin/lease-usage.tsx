"use client";

import { Bar, BarChart, CartesianGrid, XAxis, YAxis } from "recharts";

import { axisProps, barGap, ChartCard, PointsTable } from "@/components/admin/charts";
import { fmtNumber, shortDay, slotColor } from "@/components/admin/format";
import { type ChartConfig, ChartContainer, ChartLegend, ChartLegendContent, ChartTooltip, ChartTooltipContent } from "@/components/ui/chart";
import type { LeaseUsage } from "@/lib/admin-metrics";
import { useI18n } from "@/lib/i18n";

const SERIES = ["analyses", "questions", "refused"] as const;
const TOTALS = ["analyses", "analyses_failed", "checks", "questions", "exports", "rate_limited", "turnstile_failed", "injection_flagged"] as const;

/** Public usage of /lease: numbers per day, refused requests and data API calls. */
export function LeaseUsageCard({ data, loading }: { data: LeaseUsage | null; loading: boolean }) {
  const { t, locale } = useI18n();
  const config = Object.fromEntries(
    SERIES.map((key, i) => [key, { label: t(`admin.lease.${key}`), color: slotColor(i + 1) }]),
  ) satisfies ChartConfig;
  const used = data ? TOTALS.some((key) => data.totals[key] > 0) : false;
  return (
    <div data-testid="lease-usage">
      <ChartCard
        title={t("admin.lease.title")}
        hint={t("admin.lease.hint")}
        loading={loading}
        empty={!used}
        table={
          <PointsTable
            points={data?.series ?? []}
            columns={SERIES.map((key) => ({ key, label: t(`admin.lease.${key}`), format: (v) => fmtNumber(v, locale) }))}
          />
        }
      >
        {data && (
          <div className="flex flex-col gap-4">
            <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              {TOTALS.map((key) => (
                <div key={key}>
                  <dt className="text-xs break-keep text-muted-foreground">{t(`admin.lease.${key}`)}</dt>
                  <dd className="text-lg font-semibold tabular-nums" data-testid={`lease-total-${key}`}>
                    {fmtNumber(data.totals[key], locale)}
                  </dd>
                </div>
              ))}
            </dl>
            <ChartContainer config={config} className="aspect-auto h-48 w-full">
              <BarChart data={data.series} accessibilityLayer>
                <CartesianGrid vertical={false} />
                <XAxis dataKey="day" tickFormatter={shortDay} {...axisProps} minTickGap={16} />
                <YAxis {...axisProps} width={32} allowDecimals={false} />
                <ChartTooltip content={<ChartTooltipContent labelFormatter={(v) => String(v)} />} />
                <ChartLegend content={<ChartLegendContent />} />
                {SERIES.map((key) => (
                  <Bar key={key} dataKey={key} fill={`var(--color-${key})`} radius={[4, 4, 0, 0]} {...barGap} />
                ))}
              </BarChart>
            </ChartContainer>
            {data.data_apis.length > 0 && (
              <table className="w-full text-sm">
                <thead className="text-left text-muted-foreground">
                  <tr>
                    <th className="py-1 pr-3 font-medium">{t("admin.lease.api")}</th>
                    <th className="py-1 pr-3 text-right font-medium">{t("admin.lease.calls")}</th>
                    <th className="py-1 pr-3 text-right font-medium">{t("admin.lease.apiErrors")}</th>
                    <th className="py-1 text-right font-medium">{t("admin.lease.quota")}</th>
                  </tr>
                </thead>
                <tbody>
                  {data.data_apis.map((api) => (
                    <tr key={api.name} className="border-t">
                      <td className="py-1 pr-3">{api.name}</td>
                      <td className="py-1 pr-3 text-right tabular-nums">{fmtNumber(api.calls, locale)}</td>
                      <td className="py-1 pr-3 text-right tabular-nums">{fmtNumber(api.errors, locale)}</td>
                      <td className="py-1 text-right tabular-nums">{fmtNumber(api.quota, locale)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        )}
      </ChartCard>
    </div>
  );
}
