"use client";

import { Loader2, type LucideIcon } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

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
import { hiringError } from "@/lib/hiring";
import { useI18n } from "@/lib/i18n";

/** A button that asks first: for deletions, closing an opening and revealing who an applicant is. */
export function ConfirmButton({ icon: Icon, label, title, body, destructive = false, onConfirm, testId }: { icon: LucideIcon; label: string; title: string; body: string; destructive?: boolean; onConfirm: () => Promise<void>; testId: string }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);

  async function confirm() {
    setBusy(true);
    try {
      await onConfirm();
      setOpen(false);
    } catch (err) {
      toast.error(hiringError(err, t));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Button variant={destructive ? "destructive" : "outline"} onClick={() => setOpen(true)} data-testid={testId}>
        <Icon /> {label}
      </Button>
      <AlertDialog open={open} onOpenChange={(next) => !busy && setOpen(next)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{title}</AlertDialogTitle>
            <AlertDialogDescription>{body}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={busy}>{t("common.cancel")}</AlertDialogCancel>
            <Button variant={destructive ? "destructive" : "default"} disabled={busy} onClick={() => void confirm()} data-testid={`${testId}-confirm`}>
              {busy && <Loader2 className="animate-spin" />} {label}
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
