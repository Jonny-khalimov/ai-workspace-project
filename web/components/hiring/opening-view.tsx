"use client";

import { ArrowLeft, Lock, LockOpen, RefreshCw, Trash2 } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";

import { ErrorState } from "@/components/error-state";
import { AuditLog } from "@/components/hiring/audit-log";
import { ConfirmButton } from "@/components/hiring/confirm-button";
import { HumanBanner, LegalNotes } from "@/components/hiring/gate";
import { OpeningForm } from "@/components/hiring/opening-form";
import { Ranking } from "@/components/hiring/ranking";
import { UploadCard } from "@/components/hiring/upload-card";
import { PageHeader } from "@/components/shell/page-header";
import { RowsSkeleton } from "@/components/shell/skeletons";
import { Button } from "@/components/ui/button";
import { type ApplicantRow, deleteOpening, getOpening, hiringError, listApplicants, type Opening, rescore, updateOpening } from "@/lib/hiring";
import { useI18n } from "@/lib/i18n";
import { useWorkspace } from "@/lib/workspace";

const POLL_MS = 2500;
const load = (id: string) => Promise.all([getOpening(id), listApplicants(id)]);

/** One opening: upload, ranking, criteria. The scores are there at once; the AI texts follow. */
export function OpeningView() {
  const { t } = useI18n();
  const { me, withTeam } = useWorkspace();
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [opening, setOpening] = useState<Opening | null>(null);
  const [applicants, setApplicants] = useState<ApplicantRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((n) => n + 1), []);

  useEffect(() => {
    let stale = false;
    load(id).then(
      ([next, rows]) => {
        if (stale) return;
        setOpening(next);
        setApplicants(rows);
        setError(null);
      },
      (err: unknown) => !stale && setError(hiringError(err, t)),
    );
    return () => {
      stale = true;
    };
  }, [id, tick, t]);

  const processing = applicants.some((a) => a.status === "processing");
  useEffect(() => {
    if (!processing) return;
    const timer = setInterval(reload, POLL_MS);
    return () => clearInterval(timer);
  }, [processing, reload]);

  async function scoreAgain() {
    setBusy(true);
    try {
      setApplicants(await rescore(id));
      toast.success(t("hiring.rescored"));
      reload();
    } catch (err) {
      toast.error(hiringError(err, t));
    } finally {
      setBusy(false);
    }
  }

  const back = (
    <Link href={withTeam("/workspace/hiring")} className="flex w-fit items-center gap-1 text-sm text-muted-foreground hover:underline">
      <ArrowLeft className="size-4" aria-hidden /> {t("hiring.title")}
    </Link>
  );
  if (!opening) {
    return (
      <div className="mx-auto flex w-full max-w-6xl flex-col gap-5 p-4 sm:p-8">
        {back}
        {error ? <ErrorState message={error} onRetry={reload} /> : <RowsSkeleton rows={5} />}
      </div>
    );
  }

  const open = opening.status === "open";
  return (
    <div className="mx-auto flex w-full max-w-6xl flex-col gap-5 p-4 sm:p-8" data-testid="opening" data-status={opening.status}>
      {back}
      <PageHeader
        title={opening.title}
        subtitle={open ? t("hiring.status.open") : t("hiring.closedHint", { date: opening.delete_on ?? "-" })}
        actions={
          <div className="flex flex-wrap gap-2">
            {open ? (
              <ConfirmButton
                icon={Lock}
                label={t("hiring.close")}
                title={t("hiring.closeTitle")}
                body={t("hiring.closeBody")}
                testId="close-opening"
                onConfirm={async () => setOpening(await updateOpening(id, { status: "closed" }))}
              />
            ) : (
              <ConfirmButton
                icon={LockOpen}
                label={t("hiring.reopen")}
                title={t("hiring.reopenTitle")}
                body={t("hiring.reopenBody")}
                testId="reopen-opening"
                onConfirm={async () => setOpening(await updateOpening(id, { status: "open" }))}
              />
            )}
            <ConfirmButton
              icon={Trash2}
              label={t("common.delete")}
              title={t("hiring.deleteTitle")}
              body={t("hiring.deleteBody", { n: opening.applicants })}
              destructive
              testId="delete-opening"
              onConfirm={async () => {
                await deleteOpening(id);
                router.push(withTeam("/workspace/hiring"));
              }}
            />
          </div>
        }
      />
      <HumanBanner />
      {open && <UploadCard openingId={id} onUploaded={reload} />}

      {opening.needs_rescore && (
        <div className="flex flex-wrap items-center gap-3 rounded-xl border p-3 text-sm" data-testid="needs-rescore">
          <p className="min-w-0 flex-1">{t("hiring.needsRescore")}</p>
          <Button disabled={busy} onClick={() => void scoreAgain()} data-testid="rescore">
            <RefreshCw /> {t("hiring.rescore")}
          </Button>
        </div>
      )}
      <Ranking applicants={applicants} criteria={opening.criteria} />

      {/* Closed when the page opens: the form is long and rarely needed. */}
      <details className="rounded-xl border p-4" data-testid="edit-criteria">
        <summary className="cursor-pointer font-medium">{t("hiring.edit")}</summary>
        <div className="mt-4">
          <OpeningForm
            key={opening.id}
            initial={opening}
            submitLabel={t("common.save")}
            onSubmit={async (fields) => {
              setOpening(await updateOpening(id, fields));
              toast.success(t("hiring.saved"));
            }}
          />
        </div>
      </details>
      {me.role === "admin" && <AuditLog openingId={id} />}
      <LegalNotes />
    </div>
  );
}
