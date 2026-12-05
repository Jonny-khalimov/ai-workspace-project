"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { createClient } from "@/lib/supabase/client";

type Mode = "login" | "signup";

const TEXT = {
  login: {
    title: "Log in",
    description: "Welcome back to AI Workspace.",
    submit: "Log in",
    switchText: "No account yet?",
    switchLink: { href: "/signup", label: "Sign up" },
  },
  signup: {
    title: "Create your workspace",
    description: "You will be the admin of your company's workspace.",
    submit: "Sign up",
    switchText: "Already have an account?",
    switchLink: { href: "/login", label: "Log in" },
  },
} as const;

export function AuthForm({ mode }: { mode: Mode }) {
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const text = TEXT[mode];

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
            // Read by the database trigger that creates the org, team and profile.
            options: {
              data: {
                full_name: String(form.get("full_name")),
                company_name: String(form.get("company_name")),
              },
            },
          })
        : await supabase.auth.signInWithPassword({ email, password });

    setPending(false);

    if (error) {
      setError(error.message);
      return;
    }
    if (!data.session) {
      // Only happens if email confirmation is turned on.
      setInfo("Check your email to confirm your account.");
      return;
    }
    // refresh() makes Server Components re-render with the new session cookie.
    router.replace("/workspace");
    router.refresh();
  }

  return (
    <Card className="w-full max-w-sm">
      <CardHeader>
        <CardTitle>{text.title}</CardTitle>
        <CardDescription>{text.description}</CardDescription>
      </CardHeader>
      <form onSubmit={handleSubmit}>
        <CardContent className="flex flex-col gap-4">
          {mode === "signup" && (
            <>
              <Field id="full_name" label="Full name" autoComplete="name" />
              <Field id="company_name" label="Company name" autoComplete="organization" />
            </>
          )}
          <Field id="email" label="Email" type="email" autoComplete="email" />
          <Field
            id="password"
            label="Password"
            type="password"
            minLength={6}
            autoComplete={mode === "signup" ? "new-password" : "current-password"}
          />
          {error && <p className="text-sm text-destructive">{error}</p>}
          {info && <p className="text-sm text-muted-foreground">{info}</p>}
        </CardContent>
        <CardFooter className="mt-4 flex flex-col gap-3">
          <Button type="submit" className="w-full" disabled={pending}>
            {pending ? "Please wait…" : text.submit}
          </Button>
          <p className="text-sm text-muted-foreground">
            {text.switchText}{" "}
            <Link href={text.switchLink.href} className="underline">
              {text.switchLink.label}
            </Link>
          </p>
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
