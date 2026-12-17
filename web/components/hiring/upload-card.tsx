"use client";

import { Loader2, Upload, X } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { hiringError, uploadApplicants, type UploadResult } from "@/lib/hiring";
import { useI18n } from "@/lib/i18n";

const MAX_FILES = 10; // hiring_max_resumes_per_upload
const MAX_MB = 8;
type Item = { key: string; file: File; links: string };

/** Many resumes at once, each with optional portfolio links. The files themselves are never stored. */
export function UploadCard({ openingId, onUploaded }: { openingId: string; onUploaded: () => void }) {
  const { t } = useI18n();
  const [items, setItems] = useState<Item[]>([]);
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<UploadResult | null>(null);

  function add(files: File[]) {
    const next = [...items, ...files.filter((f) => !items.some((x) => x.file.name === f.name && x.file.size === f.size)).map((file) => ({ key: crypto.randomUUID(), file, links: "" }))];
    if (next.length > MAX_FILES) toast.error(t("hiring.errors.too_many_files"));
    if (next.some((x) => x.file.size > MAX_MB * 1024 * 1024)) toast.error(t("career.form.tooBig", { mb: MAX_MB }));
    setItems(next.filter((x) => x.file.size <= MAX_MB * 1024 * 1024).slice(0, MAX_FILES));
    setResult(null);
  }

  async function upload() {
    setBusy(true);
    try {
      setResult(await uploadApplicants(openingId, items.map((x) => x.file), items.map((x) => x.links)));
      setItems([]);
      setConsent(false);
      onUploaded();
    } catch (err) {
      toast.error(hiringError(err, t));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card data-testid="upload-card">
      <CardHeader>
        <CardTitle>
          <h2>{t("hiring.upload.title")}</h2>
        </CardTitle>
        <CardDescription>{t("hiring.upload.hint", { n: MAX_FILES, mb: MAX_MB })}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <label className="flex h-14 cursor-pointer items-center justify-center gap-2 rounded-lg border border-dashed text-sm font-medium hover:bg-muted/50 has-focus-visible:ring-3 has-focus-visible:ring-ring/50">
          <Upload className="size-4" aria-hidden /> {t("hiring.upload.choose")}
          <input
            type="file"
            multiple
            className="sr-only"
            accept=".pdf,.docx,.hwp,.hwpx"
            disabled={busy}
            onChange={(e) => {
              add([...(e.target.files ?? [])]);
              e.target.value = "";
            }}
            data-testid="resumes-file"
          />
        </label>
        {items.length > 0 && (
          <ul className="flex flex-col gap-2">
            {items.map((item) => (
              <li key={item.key} className="flex flex-col gap-2 rounded-lg border p-2 text-sm sm:flex-row sm:items-center" data-testid="resume-item">
                <span className="min-w-0 truncate sm:w-64">{item.file.name}</span>
                <Input
                  value={item.links}
                  disabled={busy}
                  maxLength={2000}
                  placeholder={t("hiring.upload.links")}
                  aria-label={`${t("hiring.upload.links")}: ${item.file.name}`}
                  onChange={(e) => setItems(items.map((x) => (x.key === item.key ? { ...x, links: e.target.value } : x)))}
                  data-testid="resume-links"
                />
                <Button variant="ghost" size="icon-sm" disabled={busy} aria-label={t("career.form.removeFile")} onClick={() => setItems(items.filter((x) => x.key !== item.key))}>
                  <X />
                </Button>
              </li>
            ))}
          </ul>
        )}
        <div className="flex items-start gap-3">
          <Checkbox id="hiring-consent" className="mt-0.5" checked={consent} disabled={busy} onCheckedChange={(v) => setConsent(v === true)} data-testid="hiring-consent" />
          <Label htmlFor="hiring-consent" className="text-sm leading-relaxed font-normal">
            {t("hiring.upload.consent")}
          </Label>
        </div>
        <Button className="w-fit" disabled={busy || !consent || items.length === 0} onClick={() => void upload()} data-testid="upload-resumes">
          {busy && <Loader2 className="animate-spin" />} {t(busy ? "hiring.upload.uploading" : "hiring.upload.submit", { n: items.length })}
        </Button>
        {result && (
          <div className="flex flex-col gap-1 text-sm" role="status" data-testid="upload-result">
            {result.added.length > 0 && <p>{t("hiring.upload.added", { n: result.added.length })}</p>}
            {result.rejected.map((r, i) => (
              <p key={i} className="break-words text-destructive">
                {r.filename}: {r.message}
              </p>
            ))}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
