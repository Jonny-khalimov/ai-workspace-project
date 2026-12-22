"use client";

import { AlertTriangle, CalendarRange, RefreshCw, Users } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import dynamic from "next/dynamic";

import { ErrorState } from "@/components/error-state";
import { ChartCardSkeleton } from "@/components/admin/chart-skeleton";
import { addDays, fmtPct, todayKst } from "@/components/admin/format";
import { KpiCards } from "@/components/admin/kpi-cards";
import { DocumentHealthTable, FeedbackTable, SecurityEventsTable, SlowTable, UnansweredTable } from "@/components/admin/tables";
import { PageHeader } from "@/components/shell/page-header";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import {
  type Alerts,
  type Filters,
  getAlerts,
  getDocumentHealth,
  getFeedback,
  getLeaseUsage,
  getModels,
  getOverview,
  getQuota,
  getSecurityEvents,
  getSlow,
  getTimeseries,
  getUnanswered,
} from "@/lib/admin-metrics";
import { errorMessage } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { listTeams, type TeamItem } from "@/lib/teams";
import { cn } from "@/lib/utils";
import { useWorkspace } from "@/lib/workspace";

// The charts need recharts (~100 KB gzip). They load after the page shows, behind a skeleton of the
// same size, so the dashboard's first JavaScript stays small and nothing jumps when they arrive.
const loading = () => <ChartCardSkeleton />;
const QuestionsChart = dynamic(() => import("@/components/admin/charts").then((m) => m.QuestionsChart), { ssr: false, loading });
const LatencyChart = dynamic(() => import("@/components/admin/charts").then((m) => m.LatencyChart), { ssr: false, loading });
const CostChart = dynamic(() => import("@/components/admin/charts").then((m) => m.CostChart), { ssr: false, loading });
const ModelShare = dynamic(() => import("@/components/admin/charts").then((m) => m.ModelShare), { ssr: false, loading });
const QuotaGauges = dynamic(() => import("@/components/admin/charts").then((m) => m.QuotaGauges), { ssr: false, loading });
const ErrorsChart = dynamic(() => import("@/components/admin/charts").then((m) => m.ErrorsChart), { ssr: false, loading });
const LeaseUsageCard = dynamic(() => import("@/components/admin/lease-usage").then((m) => m.LeaseUsageCard), { ssr: false, loading });

type Preset = 7 | 30 | 90 | "custom";
const ALL = "__all__";

/** Loads one section; each section shows its own skeleton/error so a slow query blocks nothing else. */
function useSection<T>(load: () => Promise<T>, key: string) {
  const { t } = useI18n();
  const [state, setState] = useState<{ key: string; data: T | null; error: string | null }>({ key: "", data: null, error: null });
  useEffect(() => {
    let alive = true;
    load().then(
      (data) => alive && setState({ key, data, error: null }),
      (err: unknown) => alive && setState({ key, data: null, error: errorMessage(err, t("common.unknownError")) }),
    );
    return () => {
      alive = false;
    };
    // `key` captures every input of `load` (filters + refresh counter).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  const loading = state.key !== key;
  return { data: loading ? null : state.data, error: loading ? null : state.error, loading };
}

/**
 * /workspace/admin: the monitoring dashboard. Admins only; the page hides itself from members for
 * convenience, and the API + database refuse them anyway.
 */
export function DashboardView() {
  const { t } = useI18n();
  const { me } = useWorkspace();
  if (me.role !== "admin") {
    return (
      <div className="mx-auto w-full max-w-6xl p-4 sm:p-8">
        <PageHeader title={t("admin.title")} subtitle={t("admin.notAdmin")} />
      </div>
    );
  }
  return <Dashboard />;
}

function Dashboard() {
  const { t } = useI18n();
  const today = todayKst();
  const [preset, setPreset] = useState<Preset>(30);
  const [custom, setCustom] = useState({ from: addDays(today, -13), to: today });
  const [teamId, setTeamId] = useState<string | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [teams, setTeams] = useState<TeamItem[]>([]);

  useEffect(() => {
    listTeams().then(setTeams, () => setTeams([]));
  }, []);

  const filters: Filters = useMemo(
    () =>
      preset === "custom"
        ? { from: custom.from, to: custom.to, teamId }
        : { from: addDays(today, -(preset - 1)), to: today, teamId },
    [preset, custom, teamId, today],
  );
  const key = `${filters.from}|${filters.to}|${filters.teamId}|${refresh}`;

  const overview = useSection(() => getOverview(filters), key);
  const questions = useSection(() => getTimeseries(filters, "questions"), key);
  const latency = useSection(() => getTimeseries(filters, "latency"), key);
  const cost = useSection(() => getTimeseries(filters, "cost"), key);
  const errors = useSection(() => getTimeseries(filters, "errors"), key);
  const models = useSection(() => getModels(filters), key);
  const quota = useSection(() => getQuota(), `${refresh}`);
  const alerts = useSection(() => getAlerts(), `${refresh}`);
  const unanswered = useSection(() => getUnanswered(filters), key);
  const feedback = useSection(() => getFeedback(filters), key);
  const slow = useSection(() => getSlow(filters), key);
  const docs = useSection(() => getDocumentHealth(teamId), `${teamId}|${refresh}`);
  const lease = useSection(() => getLeaseUsage(filters), key);
  const security = useSection(() => getSecurityEvents(), `${refresh}`);

  const firstError = [overview, questions, models, unanswered].find((s) => s.error)?.error;

  return (
    <div className="mx-auto flex w-full max-w-6xl flex-col gap-4 p-4 sm:p-8">
      <PageHeader
        title={t("admin.title")}
        subtitle={t("admin.subtitle")}
        actions={
          <Button variant="outline" size="sm" onClick={() => setRefresh((n) => n + 1)}>
            <RefreshCw />
            {t("admin.refresh")}
          </Button>
        }
      />

      {/* Filters: one row above everything they filter. */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex rounded-lg border p-0.5" role="group" aria-label={t("admin.rangeCustom")}>
          {([7, 30, 90, "custom"] as const).map((p) => (
            <Button
              key={p}
              size="sm"
              variant={preset === p ? "secondary" : "ghost"}
              aria-pressed={preset === p}
              onClick={() => setPreset(p)}
            >
              {p === "custom" ? <CalendarRange /> : null}
              {p === "custom" ? t("admin.rangeCustom") : t(p === 7 ? "admin.range7" : p === 30 ? "admin.range30" : "admin.range90")}
            </Button>
          ))}
        </div>
        {preset === "custom" && <CustomRange value={custom} max={today} onApply={setCustom} />}
        <TeamFilter teams={teams} value={teamId} onChange={setTeamId} />
      </div>

      <Banners alerts={alerts.data} />
      {firstError && <ErrorState compact message={firstError} onRetry={() => setRefresh((n) => n + 1)} />}

      <KpiCards data={overview.data} loading={overview.loading} />

      <div className="grid gap-4 lg:grid-cols-2">
        <QuestionsChart data={questions.data} status={overview.data?.kpis.status} loading={questions.loading} />
        <LatencyChart data={latency.data} loading={latency.loading} />
        <CostChart data={cost.data} loading={cost.loading} />
        <ModelShare data={models.data} loading={models.loading} />
        <QuotaGauges data={quota.data} loading={quota.loading} />
        <ErrorsChart data={errors.data} loading={errors.loading} />
      </div>

      <LeaseUsageCard data={lease.data} loading={lease.loading} />
      <UnansweredTable data={unanswered.data} loading={unanswered.loading} />
      <FeedbackTable items={feedback.data?.items ?? []} loading={feedback.loading} />
      <SlowTable items={slow.data?.items ?? []} loading={slow.loading} />
      <div className="grid gap-4 lg:grid-cols-2">
        <DocumentHealthTable items={docs.data?.items ?? []} loading={docs.loading} />
        <SecurityEventsTable items={security.data ?? []} loading={security.loading} />
      </div>
    </div>
  );
}

function CustomRange({
  value,
  max,
  onApply,
}: {
  value: { from: string; to: string };
  max: string;
  onApply: (v: { from: string; to: string }) => void;
}) {
  const { t } = useI18n();
  const [draft, setDraft] = useState(value);
  const days = (Date.parse(draft.to) - Date.parse(draft.from)) / 86_400_000 + 1;
  const valid = days >= 1 && days <= 90;
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Input type="date" className="h-8 w-36" value={draft.from} max={draft.to} aria-label={t("admin.from")}
        onChange={(e) => setDraft((d) => ({ ...d, from: e.target.value }))} />
      <span className="text-muted-foreground">–</span>
      <Input type="date" className="h-8 w-36" value={draft.to} max={max} aria-label={t("admin.to")}
        onChange={(e) => setDraft((d) => ({ ...d, to: e.target.value }))} />
      <Button size="sm" disabled={!valid} onClick={() => onApply(draft)} title={valid ? undefined : "1–90"}>
        {t("admin.apply")}
      </Button>
    </div>
  );
}

function TeamFilter({ teams, value, onChange }: { teams: TeamItem[]; value: string | null; onChange: (id: string | null) => void }) {
  const { t } = useI18n();
  const items = { [ALL]: t("admin.allTeams"), ...Object.fromEntries(teams.map((team) => [team.id, team.name])) };
  return (
    <Select items={items} value={value ?? ALL} onValueChange={(v) => onChange(!v || v === ALL ? null : String(v))}>
      <SelectTrigger size="sm" className="min-w-36 max-w-56" aria-label={t("common.team")}>
        <Users className="size-3.5 text-muted-foreground" />
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={ALL}>{t("admin.allTeams")}</SelectItem>
        {teams.map((team) => (
          <SelectItem key={team.id} value={team.id}>
            {team.name}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function Banners({ alerts }: { alerts: Alerts | null }) {
  const { t } = useI18n();
  if (!alerts) return null;
  const messages = [
    ...alerts.quota.map((q) => t("admin.banner.quota", { model: q.model, pct: fmtPct(q.ratio).replace("%", "") })),
    ...(alerts.error_rate.alert
      ? [
          t("admin.banner.errorRate", {
            pct: fmtPct(alerts.error_rate.rate).replace("%", ""),
            threshold: Math.round(alerts.error_rate.threshold * 100),
            failed: alerts.error_rate.failed,
            calls: alerts.error_rate.calls,
          }),
        ]
      : []),
  ];
  if (!messages.length) return null;
  return (
    <div className="flex flex-col gap-2" role="status">
      {messages.map((m) => (
        <p key={m} className={cn("flex items-start gap-2 rounded-lg border p-3 text-sm", "border-warning-border bg-warning-subtle")}>
          <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
          {m}
        </p>
      ))}
    </div>
  );
}
