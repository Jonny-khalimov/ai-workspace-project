"use client";

import { Camera, FileUp, Loader2, X } from "lucide-react";
import { type ChangeEvent, useRef, useState } from "react";

import { PageCanvas, RedactDialog } from "@/components/lease/redact-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useI18n } from "@/lib/i18n";
import { type Page, PageError, type PageErrorKey, readPages } from "@/lib/lease/pages";

/** Choose files -> cover personal data -> thumbnails. One card for the contract, one for the registry. */
export function PagePicker({
  name,
  title,
  hint,
  max,
  pages,
  disabled,
  onChange,
}: {
  name: "contract" | "registry";
  title: string;
  hint: string;
  max: number;
  pages: Page[];
  disabled: boolean;
  onChange: (update: (pages: Page[]) => Page[]) => void;
}) {
  const { t } = useI18n();
  const files = useRef<HTMLInputElement>(null);
  const camera = useRef<HTMLInputElement>(null);
  const [reading, setReading] = useState(false);
  const [error, setError] = useState<PageErrorKey | null>(null);
  const [open, setOpen] = useState<number | null>(null);

  // A page counts as checked as soon as the user sees it in the editor.
  function show(index: number) {
    setOpen(index);
    onChange((current) => current.map((p, i) => (i === index ? { ...p, seen: true } : p)));
  }

  async function add(event: ChangeEvent<HTMLInputElement>) {
    const chosen = [...(event.target.files ?? [])];
    event.target.value = ""; // the same file can be chosen again
    if (!chosen.length) return;
    setError(null);
    setReading(true);
    try {
      const added = await readPages(chosen, max - pages.length);
      onChange((current) => [...current, ...added]);
      show(pages.length); // straight to the editor, at the first new page
    } catch (err) {
      setError(err instanceof PageError ? err.key : "damaged");
    } finally {
      setReading(false);
    }
  }

  const locked = disabled || reading || pages.length >= max;
  return (
    <Card data-testid={`picker-${name}`}>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        <CardDescription>{hint}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <div className="grid grid-cols-2 gap-2 sm:flex">
          <Button size="lg" variant="outline" disabled={locked} onClick={() => files.current?.click()}>
            <FileUp /> {t("lease.upload.choose")}
          </Button>
          <Button size="lg" variant="outline" disabled={locked} onClick={() => camera.current?.click()}>
            <Camera /> {t("lease.upload.camera")}
          </Button>
        </div>
        <input ref={files} type="file" hidden multiple accept="image/jpeg,image/png,application/pdf" onChange={add} data-testid={`${name}-files`} />
        <input ref={camera} type="file" hidden accept="image/jpeg,image/png" capture="environment" onChange={add} />
        {reading && (
          <p className="flex items-center gap-2 text-muted-foreground" role="status">
            <Loader2 className="size-4 animate-spin" /> {t("lease.upload.reading")}
          </p>
        )}
        {error && (
          <p className="text-destructive" role="alert" data-testid={`${name}-error`}>
            {t(`lease.pageErrors.${error}`, { max })}
          </p>
        )}
        {pages.length > 0 && (
          <ul className="grid grid-cols-3 gap-3 sm:grid-cols-5">
            {pages.map((page, i) => (
              <li key={page.id} className="relative flex flex-col gap-1" data-testid={`${name}-page`}>
                <button
                  type="button"
                  className="overflow-hidden rounded-md border focus-visible:ring-3 focus-visible:ring-ring/50"
                  onClick={() => show(i)}
                  disabled={disabled}
                  aria-label={t("lease.upload.edit", { n: i + 1 })}
                >
                  <PageCanvas page={page} width={320} />
                </button>
                <Badge variant={page.seen ? "secondary" : "destructive"}>
                  {page.seen ? t("lease.upload.boxes", { n: page.boxes.length }) : t("lease.upload.notSeen")}
                </Badge>
                <Button
                  size="icon-sm"
                  variant="secondary"
                  className="absolute top-1 right-1 border-border"
                  disabled={disabled}
                  aria-label={t("lease.upload.remove", { n: i + 1 })}
                  onClick={() => onChange((current) => current.filter((p) => p.id !== page.id))}
                >
                  <X />
                </Button>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
      {open !== null && pages[open] && (
        <RedactDialog
          pages={pages}
          index={open}
          onIndex={show}
          onBoxes={(id, boxes) => onChange((current) => current.map((p) => (p.id === id ? { ...p, boxes } : p)))}
          onClose={() => setOpen(null)}
        />
      )}
    </Card>
  );
}
