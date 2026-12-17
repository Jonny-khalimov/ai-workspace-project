"use client";

import { Loader2, Lock, ShieldAlert } from "lucide-react";
import Link from "next/link";
import { type Dispatch, type SetStateAction, useState } from "react";

import { PagePicker } from "@/components/lease/page-picker";
import { Turnstile } from "@/components/lease/turnstile";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { useI18n } from "@/lib/i18n";
import { extractFacts, leaseError } from "@/lib/lease/api";
import { burnPage, MAX_CONTRACT_PAGES, MAX_REGISTRY_PAGES, type Page } from "@/lib/lease/pages";
import type { Extraction } from "@/lib/lease/types";

type Pages = { contract: Page[]; registry: Page[] };

/** Step 1: pages, redaction, consent, bot check. Only the burned pictures leave the browser. */
export function UploadStep({
  pages,
  setPages,
  onDone,
}: {
  pages: Pages;
  setPages: Dispatch<SetStateAction<Pages>>;
  /** `redacted`: the contract pictures that were sent, kept in memory for "save to my documents". */
  onDone: (result: Extraction, redacted: Blob[]) => void;
}) {
  const { t } = useI18n();
  const [consent, setConsent] = useState(false);
  const [token, setToken] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0); // a new bot check for each try
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const unseen = [...pages.contract, ...pages.registry].filter((p) => !p.seen).length;
  const todo = !pages.contract.length
    ? t("lease.upload.todoPages")
    : unseen
      ? t("lease.upload.todoSeen", { n: unseen })
      : !consent
        ? t("lease.upload.todoConsent")
        : !token
          ? t("lease.upload.todoBot")
          : null;

  async function submit() {
    if (!token) return;
    setBusy(true);
    setError(null);
    try {
      const contract = await Promise.all(pages.contract.map(burnPage));
      const registry = await Promise.all(pages.registry.map(burnPage));
      onDone(await extractFacts(contract, registry, token), contract);
    } catch (err) {
      setError(leaseError(err));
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
        <div className="flex flex-col gap-1">
          <h2 className="font-semibold">{t("lease.upload.privacyTitle")}</h2>
          <p>{t("lease.upload.privacyBody")}</p>
          <p>{t("lease.upload.privacyLocal")}</p>
        </div>
      </section>

      <PagePicker
        name="contract"
        title={t("lease.upload.contract")}
        hint={t("lease.upload.contractHint", { max: MAX_CONTRACT_PAGES })}
        max={MAX_CONTRACT_PAGES}
        pages={pages.contract}
        disabled={busy}
        onChange={(update) => setPages((p) => ({ ...p, contract: update(p.contract) }))}
      />
      <PagePicker
        name="registry"
        title={t("lease.upload.registry")}
        hint={t("lease.upload.registryHint", { max: MAX_REGISTRY_PAGES })}
        max={MAX_REGISTRY_PAGES}
        pages={pages.registry}
        disabled={busy}
        onChange={(update) => setPages((p) => ({ ...p, registry: update(p.registry) }))}
      />

      <div className="flex items-start gap-3 rounded-xl border p-4">
        <Checkbox id="lease-consent" className="mt-0.5 size-5" checked={consent} disabled={busy} onCheckedChange={(v) => setConsent(v === true)} data-testid="lease-consent" />
        <div className="flex flex-col gap-1 text-sm">
          <Label htmlFor="lease-consent" className="leading-relaxed font-normal">
            {t("lease.upload.consent")}
          </Label>
          <Link href="/privacy" target="_blank" className="w-fit underline underline-offset-4">
            {t("lease.upload.privacyLink")}
          </Link>
        </div>
      </div>

      <Turnstile key={attempt} onToken={setToken} />

      {error && (
        <p className="rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-sm text-destructive" role="alert" data-testid="lease-error">
          {error}
        </p>
      )}
      <Button className="h-12 text-base" disabled={busy || todo !== null} onClick={submit} data-testid="lease-submit">
        {busy && <Loader2 className="animate-spin" />}
        {busy ? t("lease.upload.extracting") : t("lease.upload.submit")}
      </Button>
      {todo && !busy && (
        <p className="text-center text-sm text-muted-foreground" data-testid="lease-todo">
          {todo}
        </p>
      )}
      <p className="flex items-center justify-center gap-1.5 text-center text-xs text-muted-foreground">
        <Lock className="size-3.5 shrink-0" aria-hidden /> {t("lease.upload.memory")}
      </p>
    </div>
  );
}
