"use client";

import { useState } from "react";

import { ErrorState } from "@/components/error-state";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { type AuditEntry, hiringError, listAudit } from "@/lib/hiring";
import { formatDateTime, useI18n } from "@/lib/i18n";

/** Admins only (RLS): who uploaded, viewed, re-scored or exported which applicant. Loaded when opened. */
export function AuditLog({ openingId }: { openingId?: string }) {
  const { t, locale } = useI18n();
  const [entries, setEntries] = useState<AuditEntry[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  function load() {
    setError(null);
    listAudit(openingId).then(setEntries, (err: unknown) => setError(hiringError(err, t)));
  }

  return (
    <details className="rounded-xl border p-4 text-sm" onToggle={(e) => e.currentTarget.open && load()} data-testid="audit-log">
      <summary className="cursor-pointer font-medium">{t("hiring.audit.title")}</summary>
      {error && <ErrorState compact className="mt-3" message={error} onRetry={load} />}
      {entries?.length === 0 && <p className="mt-3 text-muted-foreground">{t("hiring.audit.empty")}</p>}
      {entries && entries.length > 0 && (
        <div className="mt-3 max-h-96 overflow-auto rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t("hiring.audit.when")}</TableHead>
                <TableHead>{t("hiring.audit.who")}</TableHead>
                <TableHead>{t("hiring.audit.what")}</TableHead>
                <TableHead>{t("hiring.audit.target")}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {entries.map((e) => (
                <TableRow key={e.id} data-testid="audit-row" data-action={e.action}>
                  <TableCell className="whitespace-nowrap">{formatDateTime(e.created_at, locale)}</TableCell>
                  <TableCell>{e.actor_name ?? t("hiring.audit.system")}</TableCell>
                  <TableCell>{t(`hiring.audit.action.${e.action}`)}</TableCell>
                  <TableCell>
                    {[e.opening_title, e.applicant_number !== null && t("hiring.applicant", { n: e.applicant_number })].filter(Boolean).join(" · ") || "-"}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </details>
  );
}
