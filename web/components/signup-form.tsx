"use client";

import { Building2, KeyRound } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Field, PASSWORD_PATTERN } from "@/components/form-field";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiError, errorMessage } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { createClient } from "@/lib/supabase/client";
import { canonicalKey, checkWorkerKey } from "@/lib/teams";

export type SignupType = "company" | "worker";

type Props = {
  /** From an invite link: the worker form with the key and company name already filled in. */
  preset?: { key: string; company: string };
  title?: string;
};

/**
 * Two ways to sign up:
 * - company: creates the organization; the user is its admin (signup_type "company").
 * - worker:  joins an existing organization with an employee key (signup_type "worker").
 *
 * The worker form first asks the API whether key + email + company match (for a friendly error),
 * then signs up with Supabase Auth. The database trigger checks everything AGAIN and refuses the
 * account if anything is wrong, so skipping this form and calling Auth directly does not help.
 * Every mismatch shows the same message, so the form never reveals which part was wrong.
 */
export function SignupForm({ preset, title }: Props) {
  const { t } = useI18n();
  const router = useRouter();
  const params = useSearchParams();
  const [type, setType] = useState<SignupType>(preset || params.get("type") === "worker" ? "worker" : "company");
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const worker = type === "worker";

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setInfo(null);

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

    setPending(true);
    try {
      if (key) {
        try {
          await checkWorkerKey(key, email, company);
        } catch (err) {
          setError(err instanceof ApiError && err.code === "worker_key_invalid" ? t("signup.invalid") : errorMessage(err, t("signup.invalid")));
          return;
        }
      }
      const { data, error } = await createClient().auth.signUp({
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
        // Supabase's messages are English only: show ours in the user's language.
        if (error.code === "weak_password") setError(t("auth.passwordRule"));
        else if (error.code === "user_already_exists" || error.code === "email_exists") setError(t("signup.alreadyRegistered"));
        else setError(worker ? t("signup.invalid") : error.message); // worker: the trigger refused the key
        return;
      }
      if (!data.session) {
        setInfo(t("auth.checkEmail")); // email confirmation is on (production)
        return;
      }
      router.replace("/workspace");
      router.refresh();
    } finally {
      setPending(false);
    }
  }

  return (
    <Card className="w-full max-w-md">
      <CardHeader>
        <CardTitle>{title ?? t("signup.title")}</CardTitle>
        <CardDescription>{worker ? t("signup.workerHint") : t("signup.companyHint")}</CardDescription>
      </CardHeader>
      <form onSubmit={handleSubmit}>
        <CardContent className="flex flex-col gap-4">
          {!preset && (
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
          )}
          <Field id="full_name" label={t("auth.fullName")} autoComplete="name" maxLength={100} />
          <Field
            id="company_name"
            label={t("auth.company")}
            autoComplete="organization"
            maxLength={200}
            defaultValue={preset?.company}
          />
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
              defaultValue={preset?.key ?? params.get("key") ?? undefined}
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
          {info && <p className="text-sm text-muted-foreground">{info}</p>}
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
