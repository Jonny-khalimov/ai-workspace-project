"use client";

import { Plus, Trash2 } from "lucide-react";
import { type FormEvent, useEffect, useState } from "react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { type GlossaryTerm, addGlossaryTerm, deleteGlossaryTerm, listGlossary } from "@/lib/translation";

/**
 * Feature 2: the company's own translation terms (admins). They are used in every document
 * translation and override the built-in HR glossary (e.g. 연차휴가 → "PTO").
 */
export function GlossaryCard() {
  const { t } = useI18n();
  const [terms, setTerms] = useState<GlossaryTerm[] | null>(null);
  const [source, setSource] = useState("");
  const [target, setTarget] = useState("");
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    let stale = false;
    listGlossary()
      .then((g) => !stale && setTerms(g.terms))
      .catch((err: unknown) => !stale && toast.error(errorMessage(err, t("common.unknownError"))));
    return () => {
      stale = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reload]);

  async function add(e: FormEvent) {
    e.preventDefault();
    if (!source.trim() || !target.trim()) return;
    setBusy(true);
    try {
      await addGlossaryTerm(source.trim(), target.trim());
      setSource("");
      setTarget("");
      setReload((n) => n + 1);
    } catch (err) {
      toast.error(errorMessage(err, t("common.unknownError")));
    } finally {
      setBusy(false);
    }
  }

  async function remove(id: string) {
    try {
      await deleteGlossaryTerm(id);
      setReload((n) => n + 1);
    } catch (err) {
      toast.error(errorMessage(err, t("common.unknownError")));
    }
  }

  const company = terms?.filter((term) => term.company) ?? [];
  const builtIn = terms?.filter((term) => !term.company) ?? [];

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("glossary.title")}</CardTitle>
        <CardDescription>{t("glossary.hint")}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <form onSubmit={(e) => void add(e)} className="flex flex-wrap items-center gap-2">
          <Input
            value={source}
            onChange={(e) => setSource(e.target.value)}
            placeholder={t("glossary.source")}
            aria-label={t("glossary.source")}
            maxLength={50}
            className="h-8 w-40"
          />
          <span className="text-muted-foreground">→</span>
          <Input
            value={target}
            onChange={(e) => setTarget(e.target.value)}
            placeholder={t("glossary.target")}
            aria-label={t("glossary.target")}
            maxLength={100}
            className="h-8 w-48"
          />
          <Button type="submit" size="sm" disabled={busy || !source.trim() || !target.trim()}>
            <Plus />
            {t("glossary.add")}
          </Button>
        </form>
        {terms === null ? (
          <p className="text-sm text-muted-foreground">{t("common.loading")}</p>
        ) : (
          <>
            {company.length === 0 ? (
              <p className="text-sm text-muted-foreground">{t("glossary.empty")}</p>
            ) : (
              <ul className="flex flex-col divide-y rounded-lg border">
                {company.map((term) => (
                  <li key={term.id} className="flex items-center gap-2 px-3 py-1.5 text-sm">
                    <span lang="ko">{term.source_term}</span>
                    <span className="text-muted-foreground">→</span>
                    <span lang="en" className="flex-1">{term.target_term}</span>
                    <Button
                      size="icon-sm"
                      variant="ghost"
                      onClick={() => term.id && void remove(term.id)}
                      aria-label={t("glossary.delete", { term: term.source_term })}
                    >
                      <Trash2 />
                    </Button>
                  </li>
                ))}
              </ul>
            )}
            <details className="text-sm">
              <summary className="cursor-pointer text-muted-foreground">
                {t("glossary.builtIn", { n: builtIn.length })}
              </summary>
              <div className="mt-2 flex flex-wrap gap-1.5">
                {builtIn.map((term) => (
                  <Badge key={term.source_term} variant="outline" className="font-normal">
                    {term.source_term} → {term.target_term}
                  </Badge>
                ))}
              </div>
            </details>
          </>
        )}
      </CardContent>
    </Card>
  );
}
