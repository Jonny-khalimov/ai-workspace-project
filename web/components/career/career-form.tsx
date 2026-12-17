"use client";

import { FileText, Loader2, Lock, ShieldAlert, Upload, X } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useState } from "react";

import { Turnstile } from "@/components/turnstile";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { analyze, careerError, type CareerInput } from "@/lib/career/api";
import type { SignedReport } from "@/lib/career/types";
import { useI18n } from "@/lib/i18n";
import { cn } from "@/lib/utils";

const DOCUMENTS = ".pdf,.docx,.hwp,.hwpx";
const IMAGES = ".jpg,.jpeg,.png";
const MAX_MB = 8; // the server checks again (career_max_file_mb, career_max_text_chars)
const MAX_TEXT = 12_000;
const MAX_SCREENSHOTS = 4;

const TEXTAREA =
  "w-full rounded-lg border border-input bg-transparent px-3 py-2 text-base outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:opacity-50 md:text-sm";

/** Step 1: the files and texts stay in this page's memory until "Analyze" is clicked. */
export function CareerForm({ input, setInput, onDone }: { input: CareerInput; setInput: (next: CareerInput) => void; onDone: (signed: SignedReport) => void }) {
  const { t } = useI18n();
  const [consent, setConsent] = useState(false);
  const [token, setToken] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0); // a new bot check for each try
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const todo = !input.resume
    ? t("career.form.todoResume")
    : !input.posting.length && input.postingText.trim().length < 30
      ? t("career.form.todoPosting")
      : !consent
        ? t("career.form.todoConsent")
        : !token
          ? t("career.form.todoBot")
          : null;

  function choose(key: "resume" | "letter" | "portfolio" | "posting", files: File[]) {
    setError(null);
    if (files.some((f) => f.size > MAX_MB * 1024 * 1024)) return setError(t("career.form.tooBig", { mb: MAX_MB }));
    if (key !== "posting") return setInput({ ...input, [key]: files[0] ?? null });
    const pictures = files.every((f) => f.type.startsWith("image/"));
    if (files.length > (pictures ? MAX_SCREENSHOTS : 1)) return setError(t("career.form.postingFiles", { n: MAX_SCREENSHOTS }));
    setInput({ ...input, posting: files });
  }

  async function submit() {
    if (!token) return;
    setBusy(true);
    setError(null);
    try {
      onDone(await analyze(input, token));
    } catch (err) {
      setError(careerError(err));
      setToken(null);
      setAttempt((n) => n + 1);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-4">
      <section className="flex gap-3 rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm text-amber-950 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-100">
        <ShieldAlert className="mt-0.5 size-5 shrink-0" aria-hidden />
        <div className="flex flex-col gap-1 leading-relaxed">
          <h2 className="font-semibold">{t("career.form.privacyTitle")}</h2>
          <p>{t("career.form.privacyBody")}</p>
        </div>
      </section>

      <Section title={t("career.form.resume")} hint={t("career.form.resumeHint", { mb: MAX_MB })}>
        <FilePicker name="resume" accept={DOCUMENTS} files={input.resume ? [input.resume] : []} disabled={busy} onChange={(files) => choose("resume", files)} />
      </Section>

      <Section title={t("career.form.posting")} hint={t("career.form.postingHint")}>
        <textarea
          className={cn(TEXTAREA, "min-h-32")}
          value={input.postingText}
          maxLength={MAX_TEXT}
          disabled={busy}
          placeholder={t("career.form.postingPlaceholder")}
          aria-label={t("career.form.posting")}
          onChange={(e) => setInput({ ...input, postingText: e.target.value })}
          data-testid="posting-text"
        />
        <FilePicker name="posting" accept={`${DOCUMENTS},${IMAGES}`} multiple files={input.posting} disabled={busy} onChange={(files) => choose("posting", files)} />
      </Section>

      <Section title={t("career.form.letter")} hint={t("career.form.letterHint")} optional>
        <textarea
          className={cn(TEXTAREA, "min-h-32")}
          value={input.letterText}
          maxLength={MAX_TEXT}
          disabled={busy || input.letter !== null}
          placeholder={t("career.form.letterPlaceholder")}
          aria-label={t("career.form.letter")}
          onChange={(e) => setInput({ ...input, letterText: e.target.value })}
          data-testid="letter-text"
        />
        <FilePicker name="letter" accept={DOCUMENTS} files={input.letter ? [input.letter] : []} disabled={busy} onChange={(files) => choose("letter", files)} />
      </Section>

      <Section title={t("career.form.portfolio")} hint={t("career.form.portfolioHint")} optional>
        <Input
          className="h-10"
          value={input.links}
          maxLength={2000}
          disabled={busy}
          inputMode="url"
          placeholder="https://github.com/..."
          aria-label={t("career.form.links")}
          onChange={(e) => setInput({ ...input, links: e.target.value })}
          data-testid="career-links"
        />
        <FilePicker name="portfolio" accept=".pdf" files={input.portfolio ? [input.portfolio] : []} disabled={busy} onChange={(files) => choose("portfolio", files)} />
      </Section>

      <div className="flex items-start gap-3 rounded-xl border p-4">
        <Checkbox id="career-consent" className="mt-0.5 size-5" checked={consent} disabled={busy} onCheckedChange={(v) => setConsent(v === true)} data-testid="career-consent" />
        <div className="flex flex-col gap-1 text-sm">
          <Label htmlFor="career-consent" className="leading-relaxed font-normal">
            {t("career.form.consent")}
          </Label>
          <Link href="/privacy" target="_blank" className="w-fit underline underline-offset-4">
            {t("lease.upload.privacyLink")}
          </Link>
        </div>
      </div>

      <Turnstile key={attempt} action="career" onToken={setToken} />

      {error && (
        <p className="rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-sm text-destructive" role="alert" data-testid="career-error">
          {error}
        </p>
      )}
      <Button className="h-12 text-base" disabled={busy || todo !== null} onClick={submit} data-testid="career-submit">
        {busy && <Loader2 className="animate-spin" />}
        {t(busy ? "career.form.working" : "career.form.submit")}
      </Button>
      {(todo || busy) && (
        <p className="text-center text-sm text-muted-foreground" role="status" data-testid="career-todo">
          {busy ? t("career.form.workingHint") : todo}
        </p>
      )}
      <p className="flex items-center justify-center gap-1.5 text-center text-xs text-muted-foreground">
        <Lock className="size-3.5 shrink-0" aria-hidden /> {t("career.form.memory")}
      </p>
    </div>
  );
}

function Section({ title, hint, optional = false, children }: { title: string; hint: string; optional?: boolean; children: ReactNode }) {
  const { t } = useI18n();
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>
            {title} {optional && <span className="text-sm font-normal text-muted-foreground">({t("career.form.optional")})</span>}
          </h2>
        </CardTitle>
        <CardDescription>{hint}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">{children}</CardContent>
    </Card>
  );
}

function FilePicker({ name, accept, multiple = false, files, disabled, onChange }: { name: string; accept: string; multiple?: boolean; files: File[]; disabled: boolean; onChange: (files: File[]) => void }) {
  const { t } = useI18n();
  if (files.length) {
    return (
      <div className="flex items-start gap-2 rounded-lg border bg-muted/40 p-3 text-sm" data-testid={`${name}-chosen`}>
        <FileText className="mt-0.5 size-4 shrink-0" aria-hidden />
        <ul className="min-w-0 flex-1">
          {files.map((file, i) => (
            <li key={i} className="truncate">
              {file.name}
            </li>
          ))}
        </ul>
        <Button variant="ghost" size="icon-sm" disabled={disabled} aria-label={t("career.form.removeFile")} onClick={() => onChange([])}>
          <X />
        </Button>
      </div>
    );
  }
  return (
    <label
      className={cn(
        "flex h-11 cursor-pointer items-center justify-center gap-2 rounded-lg border border-dashed text-sm font-medium hover:bg-muted/50 has-focus-visible:ring-3 has-focus-visible:ring-ring/50",
        disabled && "pointer-events-none opacity-50",
      )}
    >
      <Upload className="size-4" aria-hidden /> {t(`career.form.choose.${name as "resume" | "posting" | "letter" | "portfolio"}`)}
      <input
        type="file"
        className="sr-only"
        accept={accept}
        multiple={multiple}
        disabled={disabled}
        onChange={(e) => {
          onChange([...(e.target.files ?? [])]);
          e.target.value = "";
        }}
        data-testid={`${name}-file`}
      />
    </label>
  );
}
