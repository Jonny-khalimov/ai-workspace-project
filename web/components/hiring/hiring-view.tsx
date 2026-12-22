"use client";

import { Plus, UserSearch } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { ErrorState } from "@/components/error-state";
import { AuditLog } from "@/components/hiring/audit-log";
import { HumanBanner, LegalNotes } from "@/components/hiring/gate";
import { PageHeader } from "@/components/shell/page-header";
import { RowsSkeleton } from "@/components/shell/skeletons";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { hiringError, listOpenings, type Opening } from "@/lib/hiring";
import { formatDay, useI18n } from "@/lib/i18n";
import { useWorkspace } from "@/lib/workspace";

/** /workspace/hiring: the job openings of the company. */
export function HiringView() {
  const { t, locale } = useI18n();
  const { me, withTeam } = useWorkspace();
  const [openings, setOpenings] = useState<Opening[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let stale = false;
    listOpenings().then(
      (next) => {
        if (stale) return;
        setOpenings(next);
        setError(null);
      },
      (err: unknown) => !stale && setError(hiringError(err, t)),
    );
    return () => {
      stale = true;
    };
  }, [t, attempt]);

  return (
    <div className="mx-auto flex w-full max-w-6xl flex-col gap-5 p-4 sm:p-8">
      <PageHeader
        title={t("hiring.title")}
        subtitle={t("hiring.subtitle")}
        actions={
          <Button nativeButton={false} render={<Link href={withTeam("/workspace/hiring/new")} />} data-testid="new-opening">
            <Plus /> {t("hiring.new")}
          </Button>
        }
      />
      <HumanBanner />
      {error && <ErrorState message={error} onRetry={() => setAttempt((n) => n + 1)} />}
      {!openings && !error && <RowsSkeleton rows={4} />}
      {openings?.length === 0 && (
        <div className="flex flex-col items-center gap-3 rounded-xl border border-dashed p-8 text-center" data-testid="hiring-empty">
          <UserSearch className="size-8 text-muted-foreground" aria-hidden />
          <p className="max-w-sm text-sm text-muted-foreground">{t("hiring.empty")}</p>
        </div>
      )}
      {openings && openings.length > 0 && (
        <div className="overflow-x-auto rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t("hiring.col.title")}</TableHead>
                <TableHead>{t("hiring.col.status")}</TableHead>
                <TableHead>{t("hiring.col.applicants")}</TableHead>
                <TableHead>{t("hiring.col.created")}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {openings.map((o) => (
                <TableRow key={o.id} data-testid="opening-row" data-status={o.status}>
                  <TableCell className="max-w-96">
                    <Link href={withTeam(`/workspace/hiring/${o.id}`)} className="font-medium hover:underline">
                      {o.title}
                    </Link>
                  </TableCell>
                  <TableCell>
                    <Badge variant={o.status === "open" ? "default" : "secondary"}>{t(`hiring.status.${o.status}`)}</Badge>
                  </TableCell>
                  <TableCell className="tabular-nums">{o.applicants}</TableCell>
                  <TableCell className="whitespace-nowrap">{formatDay(o.created_at, locale)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      {me.role === "admin" && <AuditLog />}
      <LegalNotes />
    </div>
  );
}
