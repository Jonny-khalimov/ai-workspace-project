"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiError, errorMessage } from "@/lib/api";
import { formatDateTime, type MessageKey, useI18n } from "@/lib/i18n";
import { createClient } from "@/lib/supabase/client";
import { type InvitePreview, acceptInvite, lookupInvite } from "@/lib/teams";

/** API error codes → the invite page's messages. */
const ERROR_KEYS: Record<string, MessageKey> = {
  invite_invalid: "invite.invalid",
  invite_expired: "invite.expired",
  invite_revoked: "invite.revoked",
  invite_used: "invite.used",
  invite_other_org: "invite.otherOrg",
};

/**
 * /invite/<token>, public. Shows which company and teams the link joins (looked up by the
 * token's hash, rate-limited). Logged out: sign up (joins, no new company) or log in.
 * Logged in: "Join" calls accept_invite() as this user.
 */
export function InviteView() {
  const { t, locale } = useI18n();
  const router = useRouter();
  const { token } = useParams<{ token: string }>();
  const [preview, setPreview] = useState<InvitePreview | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [email, setEmail] = useState<string | null | undefined>(undefined); // undefined = still checking
  const [joining, setJoining] = useState(false);

  const describe = (err: unknown) =>
    err instanceof ApiError && err.code && ERROR_KEYS[err.code] ? t(ERROR_KEYS[err.code]) : errorMessage(err, t("invite.invalid"));

  useEffect(() => {
    lookupInvite(token)
      .then(setPreview)
      .catch((err: unknown) => setFailure(describe(err)));
    createClient()
      .auth.getSession()
      .then(({ data }) => setEmail(data.session?.user.email ?? null));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  async function join() {
    setJoining(true);
    try {
      await acceptInvite(token);
      toast.success(t("invite.joined", { org: preview?.organization_name ?? "" }));
      router.replace("/workspace");
      router.refresh();
    } catch (err) {
      setFailure(describe(err));
      setJoining(false);
    }
  }

  const statusError = preview && preview.status !== "valid" ? t(`invite.${preview.status}` as MessageKey) : null;
  const problem = failure ?? statusError;
  const q = `?invite=${encodeURIComponent(token)}`;

  return (
    <Card className="w-full max-w-md">
      <CardHeader>
        <CardTitle>{preview && !problem ? t("invite.heading", { org: preview.organization_name }) : t("invite.title")}</CardTitle>
        {preview && !problem && (
          <CardDescription>
            {t("invite.body", {
              role: preview.role === "admin" ? t("user.role.admin") : t("user.role.member"),
              teams: preview.team_names.join(", "),
            })}
          </CardDescription>
        )}
      </CardHeader>
      <CardContent className="flex flex-col gap-2 text-sm">
        {!preview && !problem && <p className="text-muted-foreground">{t("invite.loading")}</p>}
        {problem && <p className="text-destructive">{problem}</p>}
        {preview && !problem && (
          <>
            <p className="text-muted-foreground">{t("invite.expires", { date: formatDateTime(preview.expires_at, locale) })}</p>
            {email === null && <p className="text-muted-foreground">{t("invite.signupNote", { org: preview.organization_name })}</p>}
            {email && <p className="text-muted-foreground">{t("invite.loggedInAs", { email })}</p>}
          </>
        )}
      </CardContent>
      {preview && !problem && email !== undefined && (
        <CardFooter className="flex flex-col gap-2">
          {email ? (
            <Button className="w-full" onClick={() => void join()} disabled={joining}>
              {joining ? t("invite.accepting") : t("invite.accept")}
            </Button>
          ) : (
            <>
              <Button
                className="w-full"
                nativeButton={false}
                render={<Link href={`/signup${q}`} data-testid="invite-signup" />}
              >
                {t("invite.signup")}
              </Button>
              <Button className="w-full" variant="outline" nativeButton={false} render={<Link href={`/login${q}`} />}>
                {t("invite.login")}
              </Button>
            </>
          )}
        </CardFooter>
      )}
    </Card>
  );
}
