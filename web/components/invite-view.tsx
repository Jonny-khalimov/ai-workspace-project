"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";

import { SignupForm } from "@/components/signup-form";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { useI18n } from "@/lib/i18n";
import { canonicalKey, previewWorkerKey } from "@/lib/teams";

/**
 * /invite/<employee key>, public: a convenience link the admin can send instead of the bare key.
 * It opens the "Join as an employee" form with the key and the company name filled in. The worker
 * still types their own email (it must be the one the key was made for) and a password.
 * A key that doesn't work (unknown, expired, revoked, used) gets one generic message.
 */
export function InviteView() {
  const { t } = useI18n();
  const { token } = useParams<{ token: string }>();
  const key = canonicalKey(decodeURIComponent(token));
  const [company, setCompany] = useState<string | null>(null);
  const [failed, setFailed] = useState(!key);

  useEffect(() => {
    if (!key) return;
    previewWorkerKey(key).then(
      (preview) => setCompany(preview.organization_name),
      () => setFailed(true),
    );
  }, [key]);

  if (key && company) {
    return <SignupForm preset={{ key, company }} title={t("signup.inviteTitle", { org: company })} />;
  }

  return (
    <Card className="w-full max-w-md">
      <CardHeader>
        <CardTitle>{t("signup.worker")}</CardTitle>
      </CardHeader>
      <CardContent className="text-sm">
        {failed ? (
          <p className="text-destructive" data-testid="invite-invalid">
            {t("signup.inviteInvalid")}
          </p>
        ) : (
          <p className="text-muted-foreground">{t("signup.inviteLoading")}</p>
        )}
      </CardContent>
      {failed && (
        <CardFooter>
          <Button className="w-full" variant="outline" nativeButton={false} render={<Link href="/signup?type=worker" />}>
            {t("signup.enterManually")}
          </Button>
        </CardFooter>
      )}
    </Card>
  );
}
