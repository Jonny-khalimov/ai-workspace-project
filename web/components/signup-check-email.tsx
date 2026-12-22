"use client";

import { MailCheck } from "lucide-react";
import Link from "next/link";

import { buttonVariants } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { useI18n } from "@/lib/i18n";

/**
 * Replaces the sign-up form once Supabase Auth has accepted the sign-up and waits for the email
 * confirmation. There is no submit button here on purpose: submitting again only sends another
 * email and runs into the email rate limit.
 *
 * Supabase gives the same answer for an address that already has an account (so nobody can test
 * which emails are registered). The last hint covers that case without saying which one it is.
 */
export function SignupCheckEmail({ email }: { email: string }) {
  const { t } = useI18n();
  return (
    <Card role="status" className="w-full max-w-md" data-testid="signup-check-email">
      <CardHeader>
        <MailCheck className="mb-2 size-8 text-primary" aria-hidden />
        <CardTitle>
          <h1>{t("signup.checkEmailTitle")}</h1>
        </CardTitle>
        <CardDescription className="break-words">{t("signup.checkEmailSent", { email })}</CardDescription>
      </CardHeader>
      <CardContent>
        <ul className="flex list-disc flex-col gap-2 pl-5 text-sm text-muted-foreground">
          <li>{t("signup.checkEmailSpam")}</li>
          <li>{t("signup.checkEmailNewest")}</li>
          <li>{t("signup.checkEmailExisting")}</li>
        </ul>
      </CardContent>
      <CardFooter className="mt-4">
        <Link href="/login" className={buttonVariants({ className: "w-full" })}>
          {t("signup.checkEmailLogin")}
        </Link>
      </CardFooter>
    </Card>
  );
}
