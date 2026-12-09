"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useI18n } from "@/lib/i18n";
import { createClient } from "@/lib/supabase/client";

type Mode = "login" | "signup";

/**
 * Login / signup. With ?invite=<token> (from /invite/<token>):
 * - signup sends the token in the signup metadata instead of a company name; the database
 *   trigger then adds the new user to the inviting company (no new organization is created);
 * - login goes back to the invite page, where the logged-in user presses "Join".
 */
export function AuthForm({ mode }: { mode: Mode }) {
  const { t } = useI18n();
  const router = useRouter();
  const params = useSearchParams();
  const invite = params.get("invite");
  const deleted = params.get("deleted") === "1";
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const withInvite = (path: string) => (invite ? `${path}?invite=${encodeURIComponent(invite)}` : path);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setInfo(null);
    setPending(true);

    const form = new FormData(event.currentTarget);
    const email = String(form.get("email"));
    const password = String(form.get("password"));
    const supabase = createClient();

    const { data, error } =
      mode === "signup"
        ? await supabase.auth.signUp({
            email,
            password,
            // Read by the database trigger (handle_new_user): a company name creates a new
            // organization; an invite token joins the inviting one instead.
            options: {
              data: invite
                ? { full_name: String(form.get("full_name")), invite_token: invite }
                : { full_name: String(form.get("full_name")), company_name: String(form.get("company_name")) },
            },
          })
        : await supabase.auth.signInWithPassword({ email, password });

    setPending(false);

    if (error) {
      // Supabase's password-policy error is English only: show ours in the user's language.
      setError(error.code === "weak_password" ? t("auth.passwordRule") : error.message);
      return;
    }
    if (!data.session) {
      // Only happens if email confirmation is turned on.
      setInfo(t("auth.checkEmail"));
      return;
    }
    // refresh() makes Server Components re-render with the new session cookie.
    router.replace(mode === "login" && invite ? `/invite/${encodeURIComponent(invite)}` : "/workspace");
    router.refresh();
  }

  const title = mode === "login" ? t("auth.login") : invite ? t("auth.inviteSignupTitle") : t("auth.signupTitle");
  const description = mode === "login" ? t("auth.loginDescription") : invite ? null : t("auth.signupDescription");

  return (
    <Card className="w-full max-w-sm">
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        {description && <CardDescription>{description}</CardDescription>}
      </CardHeader>
      <form onSubmit={handleSubmit}>
        <CardContent className="flex flex-col gap-4">
          {mode === "signup" && (
            <>
              <Field id="full_name" label={t("auth.fullName")} autoComplete="name" />
              {!invite && <Field id="company_name" label={t("auth.company")} autoComplete="organization" />}
            </>
          )}
          {deleted && <p className="rounded-md bg-muted p-2 text-sm">{t("auth.accountDeleted")}</p>}
          <Field id="email" label={t("auth.email")} type="email" autoComplete="email" />
          <Field
            id="password"
            label={t("auth.password")}
            type="password"
            minLength={mode === "signup" ? 8 : undefined}
            // Same rule as Supabase Auth (supabase/config.jsonc): 8+ characters, letters and digits.
            pattern={mode === "signup" ? "(?=.*[A-Za-z])(?=.*\\d).{8,}" : undefined}
            title={mode === "signup" ? t("auth.passwordRule") : undefined}
            autoComplete={mode === "signup" ? "new-password" : "current-password"}
          />
          {mode === "signup" && <p className="-mt-2 text-xs text-muted-foreground">{t("auth.passwordRule")}</p>}
          {error && <p className="text-sm text-destructive">{error}</p>}
          {info && <p className="text-sm text-muted-foreground">{info}</p>}
        </CardContent>
        <CardFooter className="mt-4 flex flex-col gap-3">
          <Button type="submit" className="w-full" disabled={pending}>
            {pending ? t("auth.wait") : mode === "login" ? t("auth.login") : t("auth.signup")}
          </Button>
          <p className="text-sm text-muted-foreground">
            {mode === "login" ? t("auth.noAccount") : t("auth.haveAccount")}{" "}
            <Link href={withInvite(mode === "login" ? "/signup" : "/login")} className="underline">
              {mode === "login" ? t("auth.signup") : t("auth.login")}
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

function Field({ id, label, ...inputProps }: { id: string; label: string } & React.ComponentProps<"input">) {
  return (
    <div className="flex flex-col gap-2">
      <Label htmlFor={id}>{label}</Label>
      <Input id={id} name={id} required {...inputProps} />
    </div>
  );
}
