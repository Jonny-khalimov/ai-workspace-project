"use client";

import { TriangleAlert } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ApiError, errorMessage } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { DELETE_ACCOUNT_WORD, deleteMyAccount, deleteOrganization } from "@/lib/privacy";
import { createClient } from "@/lib/supabase/client";

type DialogProps = { open: boolean; onOpenChange: (open: boolean) => void };

/** After a deletion the session belongs to a user that no longer exists: sign out locally. */
async function leave(router: ReturnType<typeof useRouter>) {
  await createClient().auth.signOut({ scope: "local" }).catch(() => undefined);
  router.replace("/login?deleted=1");
  router.refresh();
}

/** Delete my account: type "삭제" to confirm. */
export function DeleteAccountDialog({ open, onOpenChange }: DialogProps) {
  const { t } = useI18n();
  const router = useRouter();
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      await deleteMyAccount(typed.trim());
      await leave(router);
    } catch (err) {
      setError(err instanceof ApiError && err.code === "last_admin" ? t("privacy.lastAdmin") : errorMessage(err, t("common.unknownError")));
      setBusy(false);
    }
  }

  return (
    <AlertDialog
      open={open}
      onOpenChange={(next) => {
        if (busy) return;
        onOpenChange(next);
        if (!next) {
          setTyped("");
          setError(null);
        }
      }}
    >
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t("privacy.deleteAccountTitle")}</AlertDialogTitle>
          <AlertDialogDescription>{t("privacy.deleteAccountBody")}</AlertDialogDescription>
        </AlertDialogHeader>
        <label className="flex flex-col gap-1.5 text-sm">
          {t("privacy.typeToConfirm", { word: DELETE_ACCOUNT_WORD })}
          <Input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" aria-label={t("privacy.confirmInput")} />
        </label>
        {error && (
          <p className="flex items-start gap-1.5 text-sm text-destructive" role="alert">
            <TriangleAlert className="mt-0.5 size-4 shrink-0" />
            {error}
          </p>
        )}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={busy}>{t("common.cancel")}</AlertDialogCancel>
          <Button variant="destructive" disabled={busy || typed.trim() !== DELETE_ACCOUNT_WORD} onClick={() => void confirm()}>
            {busy ? t("privacy.deleting") : t("privacy.deleteAccount")}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

/** Delete the organization (admins): first "I understand", then type the company name. */
export function DeleteOrganizationDialog({ open, onOpenChange, orgName }: DialogProps & { orgName: string }) {
  const { t } = useI18n();
  const router = useRouter();
  const [step, setStep] = useState<1 | 2>(1);
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function reset() {
    setStep(1);
    setTyped("");
    setError(null);
  }

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      await deleteOrganization(typed.trim());
      await leave(router);
    } catch (err) {
      setError(errorMessage(err, t("common.unknownError")));
      setBusy(false);
    }
  }

  return (
    <AlertDialog
      open={open}
      onOpenChange={(next) => {
        if (busy) return;
        onOpenChange(next);
        if (!next) reset();
      }}
    >
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t("privacy.deleteOrgTitle", { name: orgName })}</AlertDialogTitle>
          <AlertDialogDescription>{step === 1 ? t("privacy.deleteOrgBody") : t("privacy.deleteOrgStep2")}</AlertDialogDescription>
        </AlertDialogHeader>
        {step === 2 && (
          <label className="flex flex-col gap-1.5 text-sm">
            {t("privacy.typeCompany", { name: orgName })}
            <Input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" aria-label={t("privacy.confirmInput")} />
          </label>
        )}
        {error && (
          <p className="flex items-start gap-1.5 text-sm text-destructive" role="alert">
            <TriangleAlert className="mt-0.5 size-4 shrink-0" />
            {error}
          </p>
        )}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={busy}>{t("common.cancel")}</AlertDialogCancel>
          {step === 1 ? (
            <Button variant="destructive" onClick={() => setStep(2)}>
              {t("privacy.understand")}
            </Button>
          ) : (
            <Button variant="destructive" disabled={busy || typed.trim() !== orgName.trim()} onClick={() => void confirm()}>
              {busy ? t("privacy.deleting") : t("privacy.deleteOrg")}
            </Button>
          )}
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
