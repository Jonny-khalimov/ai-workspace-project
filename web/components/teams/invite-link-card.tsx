"use client";

import { Copy, RotateCcw } from "lucide-react";
import { useEffect, useState } from "react";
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
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { getInviteLink, regenerateInviteLink } from "@/lib/teams";

/** The company's one invite link. Not a secret: it only fills in the company name on the sign-up form. */
export function InviteLinkCard() {
  const { t } = useI18n();
  const [url, setUrl] = useState("");
  const [confirming, setConfirming] = useState(false);

  useEffect(() => {
    getInviteLink().then(
      (link) => setUrl(link.url),
      (err: unknown) => toast.error(errorMessage(err, t("common.unknownError"))),
    );
  }, [t]);

  async function copy() {
    try {
      await navigator.clipboard.writeText(url);
      toast.success(t("teams.copied"));
    } catch {
      toast.error(t("common.unknownError"));
    }
  }

  async function regenerate() {
    setConfirming(false);
    try {
      setUrl((await regenerateInviteLink()).url);
      toast.success(t("teams.inviteRegenerated"));
    } catch (err) {
      toast.error(errorMessage(err, t("common.unknownError")));
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("teams.invite")}</CardTitle>
        <CardDescription>{t("teams.inviteHint")}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-2 sm:flex-row">
        <Input readOnly value={url} aria-label={t("teams.invite")} className="font-mono text-xs" data-testid="invite-link" />
        <Button variant="outline" disabled={!url} onClick={() => void copy()}>
          <Copy />
          {t("teams.copyLink")}
        </Button>
        <Button variant="ghost" disabled={!url} onClick={() => setConfirming(true)} data-testid="invite-regenerate">
          <RotateCcw />
          {t("teams.inviteRegenerate")}
        </Button>
      </CardContent>
      <AlertDialog open={confirming} onOpenChange={setConfirming}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("teams.inviteRegenerateTitle")}</AlertDialogTitle>
            <AlertDialogDescription>{t("teams.inviteRegenerateBody")}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("common.cancel")}</AlertDialogCancel>
            <Button onClick={() => void regenerate()}>{t("teams.inviteRegenerate")}</Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </Card>
  );
}
