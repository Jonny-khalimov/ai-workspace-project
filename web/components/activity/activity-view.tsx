"use client";

import { CheckCheck, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { ErrorState } from "@/components/error-state";
import { ActivityItem } from "@/components/activity/activity-item";
import { PageHeader } from "@/components/shell/page-header";
import { RowsSkeleton } from "@/components/shell/skeletons";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import {
  ACTIVITY_READ_EVENT,
  ACTIVITY_TYPES,
  type ActivityEvent,
  type ActivityFilters,
  type ActivityType,
  getActivitySettings,
  listActivity,
  markAllRead,
  saveActivitySettings,
} from "@/lib/activity";
import { errorMessage } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { listMembers, type Member } from "@/lib/teams";
import { useWorkspace } from "@/lib/workspace";

const ALL = "__all__";
const PAGE = 50;

type Filters = Required<Pick<ActivityFilters, "type" | "userId" | "result">> & { from: string; to: string };

/**
 * /workspace/activity. Admins see the organization's events and the filters; members see only
 * their own meetings' events. The API and RLS decide that: this page only hides the controls.
 */
export function ActivityView() {
  const { t } = useI18n();
  const { me } = useWorkspace();
  const admin = me.role === "admin";
  const [filters, setFilters] = useState<Filters>({ type: null, userId: null, result: null, from: "", to: "" });
  const [limit, setLimit] = useState(PAGE);
  const [refresh, setRefresh] = useState(0);
  const [members, setMembers] = useState<Member[]>([]);
  const [state, setState] = useState<{ total: number; items: ActivityEvent[] } | null>(null);
  const [error, setError] = useState<string | null>(null);

  const update = (change: Partial<Filters>) => {
    setFilters((prev) => ({ ...prev, ...change }));
    setLimit(PAGE);
  };

  useEffect(() => {
    if (admin) listMembers().then(setMembers, () => setMembers([]));
    const reload = () => setRefresh((n) => n + 1);
    window.addEventListener(ACTIVITY_READ_EVENT, reload);
    return () => window.removeEventListener(ACTIVITY_READ_EVENT, reload);
  }, [admin]);

  useEffect(() => {
    let stale = false; // a slow answer for old filters must not replace a newer one
    // "Show more" asks for a bigger page from the start: new events can't shift rows between pages.
    listActivity({ ...filters, limit: Math.min(limit, 100) })
      .then(async (first) => {
        const items = [...first.items];
        while (items.length < Math.min(limit, first.total)) {
          const next = await listActivity({ ...filters, limit: 100, offset: items.length });
          if (next.items.length === 0) break;
          items.push(...next.items);
        }
        return { total: first.total, items: [...new Map(items.map((e) => [e.id, e])).values()] };
      })
      .then(
        (next) => {
          if (stale) return;
          setState(next);
          setError(null);
        },
        (err: unknown) => !stale && setError(errorMessage(err, t("common.unknownError"))),
      );
    return () => {
      stale = true;
    };
  }, [filters, limit, refresh, t]);

  const typeItems: Record<string, string> = {
    [ALL]: t("activity.allTypes"),
    ...Object.fromEntries(ACTIVITY_TYPES.map((type) => [type, t(`activity.types.${type}`)])),
  };
  const memberItems: Record<string, string> = {
    [ALL]: t("activity.allMembers"),
    ...Object.fromEntries(members.map((m) => [m.user_id, m.full_name || m.email || m.user_id])),
  };
  const resultItems: Record<string, string> = { [ALL]: t("activity.allResults"), ok: t("activity.ok"), failed: t("activity.failed") };

  return (
    <div className="mx-auto flex w-full max-w-5xl flex-col gap-4 p-4 sm:p-8">
      <PageHeader title={t("activity.title")} subtitle={t(admin ? "activity.subtitle" : "activity.subtitleMember")} />
      <div className="flex flex-wrap items-center gap-2">
        {admin && (
          <>
            <Filter label={t("activity.type")} items={typeItems} value={filters.type} onChange={(v) => update({ type: v as ActivityType | null })} />
            <Filter label={t("activity.member")} items={memberItems} value={filters.userId} onChange={(v) => update({ userId: v })} />
          </>
        )}
        <Filter label={t("activity.result")} items={resultItems} value={filters.result} onChange={(v) => update({ result: v as "ok" | "failed" | null })} />
        <Input type="date" className="h-8 w-36" aria-label={t("admin.from")} max={filters.to || undefined} value={filters.from} onChange={(e) => update({ from: e.target.value })} />
        <Input type="date" className="h-8 w-36" aria-label={t("admin.to")} min={filters.from || undefined} value={filters.to} onChange={(e) => update({ to: e.target.value })} />
        <div className="ml-auto flex gap-1">
          <Button size="icon-sm" variant="ghost" aria-label={t("admin.refresh")} onClick={() => setRefresh((n) => n + 1)}>
            <RefreshCw />
          </Button>
          <Button
            size="sm"
            variant="outline"
            data-testid="activity-mark-read"
            onClick={() => void markAllRead().catch((err: unknown) => toast.error(errorMessage(err, t("common.unknownError"))))}
          >
            <CheckCheck />
            {t("activity.markRead")}
          </Button>
        </div>
      </div>

      {error && <ErrorState message={error} onRetry={() => setRefresh((n) => n + 1)} />}
      {!state && !error && <RowsSkeleton rows={6} />}
      {state && state.items.length === 0 && <p className="text-sm text-muted-foreground">{t("activity.empty")}</p>}
      {state && state.items.length > 0 && (
        <ul className="divide-y overflow-hidden rounded-lg border" data-testid="activity-list">
          {state.items.map((event) => (
            <ActivityItem key={event.id} event={event} />
          ))}
        </ul>
      )}
      {state && state.items.length < state.total && (
        <Button variant="outline" className="self-center" onClick={() => setLimit((n) => n + PAGE)}>
          {t("activity.more", { n: state.total - state.items.length })}
        </Button>
      )}
      {admin && <FailedSignupEmails />}
      <p className="text-xs text-muted-foreground">{t("activity.retention")}</p>
    </div>
  );
}

function Filter({
  label,
  items,
  value,
  onChange,
}: {
  label: string;
  items: Record<string, string>;
  value: string | null;
  onChange: (value: string | null) => void;
}) {
  return (
    <Select items={items} value={value ?? ALL} onValueChange={(v) => onChange(!v || v === ALL ? null : v)}>
      <SelectTrigger size="sm" className="w-40" aria-label={label}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {Object.entries(items).map(([key, text]) => (
          <SelectItem key={key} value={key}>
            {text}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/** Off by default: the bell already shows failures, an email for each would be spam. */
function FailedSignupEmails() {
  const { t } = useI18n();
  const [on, setOn] = useState<boolean | null>(null);
  useEffect(() => {
    getActivitySettings().then((s) => setOn(s.notify_failed_signups), () => setOn(null));
  }, []);
  if (on === null) return null;

  async function save(next: boolean) {
    setOn(next);
    try {
      await saveActivitySettings({ notify_failed_signups: next });
    } catch (err) {
      setOn(!next);
      toast.error(errorMessage(err, t("common.unknownError")));
    }
  }

  return (
    <label className="flex w-fit cursor-pointer items-center gap-2 text-sm">
      <Checkbox checked={on} onCheckedChange={(next) => void save(next === true)} />
      {t("activity.emailSetting")}
    </label>
  );
}
