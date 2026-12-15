"use client";

import { Bell } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";

import { ActivityItem } from "@/components/activity/activity-item";
import { Button, buttonVariants } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { ACTIVITY_READ_EVENT, type ActivityEvent, getUnreadCount, listActivity, markAllRead } from "@/lib/activity";
import { errorMessage } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { useWorkspace } from "@/lib/workspace";

const POLL_MS = 30_000;
const LATEST = 8;

/** The bell in the top bar. Admins: the whole organization. Members: only their own meetings. */
export function ActivityBell() {
  const { t } = useI18n();
  const { withTeam } = useWorkspace();
  const [count, setCount] = useState(0);
  const [open, setOpen] = useState(false);
  const [events, setEvents] = useState<ActivityEvent[] | null>(null);

  const refreshCount = useCallback(() => {
    // A failed poll keeps the old number: the next one is 30 seconds away.
    if (document.visibilityState === "visible") getUnreadCount().then(setCount, () => undefined);
  }, []);

  useEffect(() => {
    refreshCount();
    const timer = setInterval(refreshCount, POLL_MS);
    document.addEventListener("visibilitychange", refreshCount); // back to this tab: update at once
    window.addEventListener(ACTIVITY_READ_EVENT, refreshCount);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", refreshCount);
      window.removeEventListener(ACTIVITY_READ_EVENT, refreshCount);
    };
  }, [refreshCount]);

  function load() {
    listActivity({ limit: LATEST }).then(
      (page) => setEvents(page.items),
      (err: unknown) => toast.error(errorMessage(err, t("common.unknownError"))),
    );
  }

  async function readAll() {
    try {
      await markAllRead();
      load();
    } catch (err) {
      toast.error(errorMessage(err, t("common.unknownError")));
    }
  }

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (next) {
          load();
          refreshCount();
        }
      }}
    >
      <PopoverTrigger
        render={
          <Button variant="ghost" size="icon-sm" className="relative" aria-label={t("activity.bell", { n: count })} data-testid="activity-bell" />
        }
      >
        <Bell />
        {count > 0 && (
          <span
            className="absolute -top-1 -right-1 flex h-4 min-w-4 items-center justify-center rounded-full bg-destructive px-1 text-[10px] leading-none font-semibold text-white"
            data-testid="activity-unread"
          >
            {count > 99 ? "99+" : count}
          </span>
        )}
      </PopoverTrigger>
      <PopoverContent align="end" className="w-[min(24rem,calc(100vw-1.5rem))] gap-0 p-0">
        <div className="flex items-center justify-between border-b px-3 py-2">
          <p className="font-medium">{t("activity.title")}</p>
          <Button size="xs" variant="ghost" disabled={count === 0} onClick={() => void readAll()}>
            {t("activity.markRead")}
          </Button>
        </div>
        {events === null ? (
          <p className="p-4 text-muted-foreground">{t("common.loading")}</p>
        ) : events.length === 0 ? (
          <p className="p-4 text-muted-foreground">{t("activity.empty")}</p>
        ) : (
          <ul className="max-h-96 divide-y overflow-y-auto">
            {events.map((event) => (
              <ActivityItem key={event.id} event={event} compact />
            ))}
          </ul>
        )}
        <Link
          href={withTeam("/workspace/activity")}
          onClick={() => setOpen(false)}
          className={buttonVariants({ variant: "ghost", size: "sm", className: "m-1" })}
        >
          {t("activity.seeAll")}
        </Link>
      </PopoverContent>
    </Popover>
  );
}
