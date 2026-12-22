"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Field } from "@/components/form-field";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { reportLoginFailed } from "@/lib/activity";
import { useI18n } from "@/lib/i18n";

/** The Supabase client (~60 KB) is only needed when the form is sent, so it loads then. */
const loadSupabase = () => import("@/lib/supabase/client").then((m) => m.createClient());

/** Login with email + password (Supabase Auth). Sign-up lives in signup-form.tsx. */
export function LoginForm() {
  const { t } = useI18n();
  const router = useRouter();
  const deleted = useSearchParams().get("deleted") === "1";
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setPending(true);
    const form = new FormData(event.currentTarget);
    const email = String(form.get("email")).trim();
    const { error } = await (await loadSupabase()).auth.signInWithPassword({
      email,
      password: String(form.get("password")),
    });
    setPending(false);
    if (error) {
      // One message for every cause (wrong password, unknown email, not confirmed, too many tries).
      // Only the admins of this person's organization see the exact reason.
      reportLoginFailed(email, error.code);
      setError(t("auth.loginFailed"));
      return;
    }
    // refresh() makes Server Components re-render with the new session cookie.
    router.replace("/workspace");
    router.refresh();
  }

  return (
    <Card className="w-full max-w-sm">
      <CardHeader>
        <CardTitle>
          {/* The page title (h1): login has no other heading. */}
          <h1>{t("auth.login")}</h1>
        </CardTitle>
        <CardDescription>{t("auth.loginDescription")}</CardDescription>
      </CardHeader>
      <form onSubmit={handleSubmit}>
        <CardContent className="flex flex-col gap-4">
          {deleted && <p className="rounded-md bg-muted p-2 text-sm">{t("auth.accountDeleted")}</p>}
          <Field id="email" label={t("auth.email")} type="email" autoComplete="email" />
          <Field id="password" label={t("auth.password")} type="password" autoComplete="current-password" />
          {error && (
            <p role="alert" className="text-sm text-destructive" data-testid="login-error">
              {error}
            </p>
          )}
        </CardContent>
        <CardFooter className="mt-4 flex flex-col gap-3">
          <Button type="submit" className="w-full" disabled={pending}>
            {pending ? t("auth.wait") : t("auth.login")}
          </Button>
          <p className="text-sm text-muted-foreground">
            {t("auth.noAccount")}{" "}
            <Link href="/signup" className="underline">
              {t("auth.signup")}
            </Link>
          </p>
          <Link href="/privacy" className="text-xs text-muted-foreground underline">
            {t("privacy.title")}
          </Link>
        </CardFooter>
      </form>
    </Card>
  );
}
