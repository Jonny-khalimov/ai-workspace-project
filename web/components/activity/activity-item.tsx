"use client";

import { KeyRound, LogIn, LogOut, MailCheck, MailX, Mic, MicOff, TriangleAlert, UserMinus, UserPlus, UserSearch, UserX } from "lucide-react";
import Link from "next/link";

import { Badge } from "@/components/ui/badge";
import type { ActivityEvent, ActivityType } from "@/lib/activity";
import { formatDateTime, useI18n } from "@/lib/i18n";
import { cn } from "@/lib/utils";
import { useWorkspace } from "@/lib/workspace";

const ICONS: Record<ActivityType, typeof LogIn> = {
  member_signed_up: UserPlus,
  member_logged_in: LogIn,
  member_logged_out: LogOut,
  member_deleted_profile: UserMinus,
  signup_failed: TriangleAlert,
  login_failed: TriangleAlert,
  key_emailed: MailCheck,
  key_email_failed: MailX,
  key_revoked: KeyRound,
  meeting_processed: Mic,
  meeting_failed: MicOff,
  applicants_processed: UserSearch,
  applicants_failed: UserX,
};

/** One event, used by the bell (compact) and the activity page. Failures are red, with the reason. */
export function ActivityItem({ event, compact = false }: { event: ActivityEvent; compact?: boolean }) {
  const { t, locale } = useI18n();
  const { withTeam } = useWorkspace();
  const Icon = ICONS[event.type];
  const reason = locale === "ko" ? event.reason_ko : event.reason_en;
  const who = event.name ?? event.email ?? t("activity.someone");
  return (
    <li
      className={cn("flex items-start gap-3 px-3 py-2.5 text-sm", event.unread && "bg-primary/5", event.failed && "bg-destructive/5")}
      data-testid="activity-item"
      data-type={event.type}
      data-reason={event.reason ?? ""}
      data-unread={event.unread}
    >
      <Icon className={cn("mt-0.5 size-4 shrink-0 text-muted-foreground", event.failed && "text-destructive")} aria-hidden />
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <p className={cn("break-words", event.unread && "font-medium")}>
          <span className={cn(event.failed && "text-destructive")}>{t(`activity.types.${event.type}`)}</span>
          {" · "}
          {who}
          {event.name && event.email && <span className="font-normal text-muted-foreground"> ({event.email})</span>}
        </p>
        {event.meeting_id && (
          <Link href={withTeam(`/workspace/meetings/${event.meeting_id}`)} className="w-fit text-primary hover:underline">
            {event.meeting_title}
          </Link>
        )}
        {event.opening_id && (
          <Link href={withTeam(`/workspace/hiring/${event.opening_id}`)} className="w-fit text-primary hover:underline">
            {event.opening_title}
          </Link>
        )}
        {reason && (
          <p className={cn("text-xs", event.failed ? "text-destructive" : "text-muted-foreground")}>
            {reason}
            {!compact && <code className="ml-1.5 opacity-70">{event.reason}</code>}
          </p>
        )}
        <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
          <time dateTime={event.created_at}>{formatDateTime(event.created_at, locale)}</time>
          {event.device && <span>{event.device}</span>}
          {!compact && event.actor_name && <span>{t("activity.by", { name: event.actor_name })}</span>}
          {event.source === "client" && (
            <Badge variant="outline" title={t("activity.clientHint")}>
              {t("activity.client")}
            </Badge>
          )}
          {!compact && event.request_id && <span className="font-mono">ID {event.request_id.slice(0, 8)}</span>}
        </p>
      </div>
      {event.unread && <span className="mt-1.5 size-2 shrink-0 rounded-full bg-primary" aria-label={t("activity.unread")} />}
    </li>
  );
}
