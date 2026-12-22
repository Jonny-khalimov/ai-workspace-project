"use client";

import { Building2, KeyRound } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";

import { Field, PASSWORD_PATTERN } from "@/components/form-field";
import { SignupCheckEmail } from "@/components/signup-check-email";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiError, errorMessage } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { canonicalKey, checkWorkerKey, getInvitedCompany, reportSignupFailed } from "@/lib/teams";

/** The Supabase client (~60 KB) is only needed when the form is sent, so it loads then. */
const loadSupabase = () => import("@/lib/supabase/client").then((m) => m.createClient());

export type SignupType = "company" | "worker";

/**
 * Two ways to sign up:
 * - company: creates the organization; the user is its admin (signup_type "company").
 * - worker:  joins an existing organization with an employee key (signup_type "worker").
 *
 * The worker form first asks the API whether key + email + company match (for a friendly error),
 * then signs up with Supabase Auth. The database trigger checks everything AGAIN and refuses the
 * account if anything is wrong, so skipping this form and calling Auth directly does not help.
 * Every mismatch shows the same message, so the form never reveals which part was wrong.
 *
 * The company's invite link is /signup?type=employee&org=<public id>. The id is not a secret: it
 * only fills in the company name. The key comes by email and is typed in, so it never sits in a URL
 * (browser history, logs, Referer headers). Without a (valid) org the worker types the company name.
 */

/** Supabase's error -> the code we report. "Could not send the email" has no code of its own. */
function failureCode(error: { code?: string; message: string }): string {
  if (error.code === "email_address_not_authorized" || /sending confirmation/i.test(error.message)) return "email_send_failed";
  return error.code ?? "unknown";
}

export function SignupForm() {
  const { t } = useI18n();
  const router = useRouter();
  const params = useSearchParams();
  const [type, setType] = useState<SignupType>(params.get("type") === "employee" ? "worker" : "company");
  const [error, setError] = useState<string | null>(null);
  // Set once the account waits for its email confirmation: the form is replaced by "check your email".
  const [sentTo, setSentTo] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const worker = type === "worker";

  const inviteId = params.get("org");
  // The answer for ONE invite id; company null = the link no longer works.
  const [invite, setInvite] = useState<{ id: string; company: string | null } | null>(null);
  useEffect(() => {
    if (!inviteId) return;
    let stale = false;
    getInvitedCompany(inviteId).then(
      (r) => !stale && setInvite({ id: inviteId, company: r.company_name }),
      () => !stale && setInvite({ id: inviteId, company: null }),
    );
    return () => {
      stale = true;
    };
  }, [inviteId]);
  const answered = worker && inviteId !== null && invite?.id === inviteId;
  const invitedCompany = answered ? invite.company : null;

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);

    const form = new FormData(event.currentTarget);
    const fullName = String(form.get("full_name")).trim();
    const company = String(form.get("company_name")).trim();
    const email = String(form.get("email")).trim();
    const password = String(form.get("password"));
    const key = worker ? canonicalKey(String(form.get("worker_key"))) : null;
    if (worker && !key) {
      setError(t("signup.keyFormat"));
      return;
    }

    const signup = key ? { key, email, company_name: company, invite_id: inviteId } : null;
    setPending(true);
    try {
      if (signup) {
        try {
          await checkWorkerKey(signup);
        } catch (err) {
          setError(err instanceof ApiError && err.code === "worker_key_invalid" ? t("signup.invalid") : errorMessage(err, t("signup.invalid")));
          return;
        }
      }
      const { data, error } = await (await loadSupabase()).auth.signUp({
        email,
        password,
        // Read by the database trigger (handle_new_user), which decides everything.
        options: {
          data: key
            ? { signup_type: "worker", full_name: fullName, company_name: company, worker_key: key }
            : { signup_type: "company", full_name: fullName, company_name: company },
        },
      });
      if (error) {
        // The exact reason is for the admins; the person signing up gets a general message (the
        // password rule is about their own input, so that one is shown).
        if (signup) reportSignupFailed(signup, failureCode(error));
        if (error.code === "weak_password") setError(t("auth.passwordRule"));
        else if (error.code === "user_already_exists" || error.code === "email_exists") setError(t("signup.alreadyRegistered"));
        else setError(t("signup.failed"));
        return;
      }
      if (!data.session) {
        setSentTo(email); // email confirmation is on (production)
        return;
      }
      router.replace("/workspace");
      router.refresh();
    } finally {
      setPending(false);
    }
  }

  if (sentTo) return <SignupCheckEmail email={sentTo} />;

  return (
    <Card className="w-full max-w-md">
      <CardHeader>
        <CardTitle>
          <h1>{t("signup.title")}</h1>
        </CardTitle>
        <CardDescription>{worker ? t("signup.workerHint") : t("signup.companyHint")}</CardDescription>
      </CardHeader>
      <form onSubmit={handleSubmit}>
        <CardContent className="flex flex-col gap-4">
          <fieldset className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <legend className="mb-2 text-sm font-medium">{t("signup.chooseType")}</legend>
            <TypeCard
              value="company"
              current={type}
              onSelect={setType}
              icon={<Building2 className="size-4" />}
              label={t("signup.company")}
            />
            <TypeCard
              value="worker"
              current={type}
              onSelect={setType}
              icon={<KeyRound className="size-4" />}
              label={t("signup.worker")}
            />
          </fieldset>
          <Field id="full_name" label={t("auth.fullName")} autoComplete="name" maxLength={100} />
          {invitedCompany ? (
            <div className="flex flex-col gap-1">
              <Field id="company_name" key="invited" label={t("auth.company")} value={invitedCompany} readOnly className="bg-muted" />
              <button
                type="button"
                className="w-fit text-xs text-muted-foreground underline"
                onClick={() => router.replace("/signup?type=employee")}
                data-testid="wrong-company"
              >
                {t("signup.wrongCompany")}
              </button>
            </div>
          ) : (
            <Field
              id="company_name"
              key="typed"
              label={t("auth.company")}
              autoComplete="organization"
              maxLength={200}
              hint={answered ? t("signup.inviteInvalid") : undefined}
            />
          )}
          <Field
            id="email"
            label={t("auth.email")}
            type="email"
            autoComplete="email"
            hint={worker ? t("signup.emailHint") : undefined}
          />
          {worker && (
            <Field
              id="worker_key"
              label={t("signup.key")}
              hint={t("signup.keyHint")}
              autoComplete="off"
              autoCapitalize="characters"
              spellCheck={false}
              placeholder="ABC-XXXX-XXXX"
              maxLength={20}
              className="font-mono uppercase"
            />
          )}
          <Field
            id="password"
            label={t("auth.password")}
            type="password"
            minLength={8}
            pattern={PASSWORD_PATTERN}
            title={t("auth.passwordRule")}
            autoComplete="new-password"
            hint={t("auth.passwordRule")}
          />
          {error && (
            <p role="alert" className="text-sm text-destructive" data-testid="signup-error">
              {error}
            </p>
          )}
        </CardContent>
        <CardFooter className="mt-4 flex flex-col gap-3">
          <Button type="submit" className="w-full" disabled={pending}>
            {pending ? t("auth.wait") : worker ? t("signup.worker") : t("signup.company")}
          </Button>
          <p className="text-sm text-muted-foreground">
            {t("auth.haveAccount")}{" "}
            <Link href="/login" className="underline">
              {t("auth.login")}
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

/** One of the two choices: a radio button that looks like a card (keyboard + screen reader friendly). */
function TypeCard({
  value,
  current,
  onSelect,
  icon,
  label,
}: {
  value: SignupType;
  current: SignupType;
  onSelect: (value: SignupType) => void;
  icon: React.ReactNode;
  label: string;
}) {
  const active = value === current;
  return (
    <label
      data-testid={`signup-type-${value}`}
      data-active={active}
      className="flex cursor-pointer items-center gap-2 rounded-lg border p-3 text-sm transition-colors has-focus-visible:ring-2 has-focus-visible:ring-ring data-[active=true]:border-primary data-[active=true]:bg-primary/5"
    >
      <input
        type="radio"
        name="signup_type"
        value={value}
        checked={active}
        onChange={() => onSelect(value)}
        className="sr-only"
      />
      {icon}
      <span className="font-medium">{label}</span>
    </label>
  );
}
