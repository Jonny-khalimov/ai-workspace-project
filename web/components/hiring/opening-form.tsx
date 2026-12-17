"use client";

import { Loader2, Plus, Sparkles, Trash2 } from "lucide-react";
import { type FormEvent, useState } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { EDUCATION_LEVELS, type EducationLevel, type Requirement } from "@/lib/career/types";
import { extractCriteria, hiringError, type OpeningFields } from "@/lib/hiring";
import { useI18n } from "@/lib/i18n";

/** `skillsText` is what is typed; it becomes `skills` when the form is saved. */
type Row = Requirement & { key: number; skillsText: string };

const MAX_PORTFOLIO_PERCENT = 50;
const TEXTAREA =
  "min-h-40 w-full rounded-lg border border-input bg-transparent px-3 py-2 text-base outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 md:text-sm";

let nextKey = 0;
const toRow = (r: Requirement): Row => ({ ...r, key: nextKey++, skillsText: r.skills.join(", ") });

function toCriteria(rows: Row[]): Requirement[] {
  return rows
    .filter((r) => r.text.trim())
    .map(({ id, text, required, match, weight, aliases, skillsText }, i) => {
      const skills = [...new Set(skillsText.split(",").map((s) => s.trim()).filter(Boolean))].slice(0, 12);
      return { id: id || `r${i + 1}`, text: text.trim(), required, match, weight, skills, aliases: Object.fromEntries(Object.entries(aliases).filter(([name]) => skills.includes(name))) };
    });
}

/** Title, job text, weighted criteria. The AI suggests criteria; a person checks, changes and saves them. */
export function OpeningForm({ initial, submitLabel, onSubmit }: { initial?: OpeningFields; submitLabel: string; onSubmit: (fields: OpeningFields) => Promise<void> }) {
  const { t } = useI18n();
  const [title, setTitle] = useState(initial?.title ?? "");
  const [description, setDescription] = useState(initial?.description ?? "");
  const [rows, setRows] = useState<Row[]>(() => (initial?.criteria ?? []).map(toRow));
  const [minYears, setMinYears] = useState(initial?.min_years ? String(initial.min_years) : "");
  const [education, setEducation] = useState<EducationLevel>(initial?.education ?? "none");
  const [portfolio, setPortfolio] = useState(String(Math.round((initial?.portfolio_weight ?? 0) * 100)));
  const [blocked, setBlocked] = useState<string[]>([]);
  const [busy, setBusy] = useState<"extract" | "save" | null>(null);
  const [error, setError] = useState<string | null>(null);

  const levels = Object.fromEntries(EDUCATION_LEVELS.map((level) => [level, t(`hiring.education.${level}`)])) as Record<EducationLevel, string>;
  const matches = { all: t("hiring.form.all"), any: t("hiring.form.any") };
  const kinds = { required: t("career.required"), preferred: t("career.preferred") };
  const change = (key: number, patch: Partial<Row>) => setRows((all) => all.map((r) => (r.key === key ? { ...r, ...patch } : r)));

  async function suggest() {
    setBusy("extract");
    setError(null);
    try {
      const found = await extractCriteria(description);
      if (!title.trim()) setTitle(found.title);
      setRows(found.criteria.map(toRow));
      setMinYears(found.min_years ? String(found.min_years) : "");
      setEducation(found.education);
      setBlocked(found.blocked);
    } catch (err) {
      setError(hiringError(err, t));
    } finally {
      setBusy(null);
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy("save");
    setError(null);
    try {
      await onSubmit({
        title: title.trim(),
        description: description.trim(),
        criteria: toCriteria(rows),
        min_years: minYears ? Number(minYears) : null,
        education,
        portfolio_weight: Number(portfolio || 0) / 100,
      });
    } catch (err) {
      setError(hiringError(err, t));
    } finally {
      setBusy(null);
    }
  }

  return (
    <form onSubmit={submit} className="flex flex-col gap-5" data-testid="opening-form">
      <Card>
        <CardContent className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="opening-title">{t("hiring.form.title")}</Label>
            <Input id="opening-title" value={title} maxLength={200} required onChange={(e) => setTitle(e.target.value)} data-testid="opening-title" />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="opening-description">{t("hiring.form.description")}</Label>
            <textarea id="opening-description" className={TEXTAREA} value={description} maxLength={12_000} placeholder={t("hiring.form.descriptionHint")} onChange={(e) => setDescription(e.target.value)} data-testid="opening-description" />
          </div>
          <div className="flex flex-col gap-1.5">
            <Button type="button" variant="outline" className="w-fit" disabled={busy !== null || description.trim().length < 30} onClick={suggest} data-testid="suggest-criteria">
              {busy === "extract" ? <Loader2 className="animate-spin" /> : <Sparkles />} {t(busy === "extract" ? "hiring.form.suggesting" : "hiring.form.suggest")}
            </Button>
            <p className="text-xs text-muted-foreground">{t("hiring.form.suggestHint")}</p>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>
            <h2>{t("hiring.form.criteria")}</h2>
          </CardTitle>
          <CardDescription>{t("hiring.form.criteriaHint")}</CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          {blocked.length > 0 && (
            <p className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-950 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-100" data-testid="blocked-criteria">
              {t("hiring.form.blocked", { items: blocked.join(", ") })}
            </p>
          )}
          {rows.map((row, i) => (
            <fieldset key={row.key} className="flex flex-col gap-3 rounded-lg border p-3" data-testid="criterion">
              <legend className="sr-only">{t("hiring.form.criterion", { n: i + 1 })}</legend>
              <div className="flex items-center gap-2">
                <Input value={row.text} maxLength={300} aria-label={t("hiring.form.criterion", { n: i + 1 })} onChange={(e) => change(row.key, { text: e.target.value })} data-testid="criterion-text" />
                <Button type="button" variant="ghost" size="icon" aria-label={t("hiring.form.remove")} onClick={() => setRows(rows.filter((r) => r.key !== row.key))}>
                  <Trash2 />
                </Button>
              </div>
              <div className="flex flex-wrap items-end gap-3 text-sm">
                <Choice label={t("hiring.form.kind")} items={kinds} value={row.required ? "required" : "preferred"} onChange={(v) => change(row.key, { required: v === "required" })} />
                <div className="flex flex-col gap-1">
                  <Label htmlFor={`weight-${row.key}`}>{t("hiring.form.weight")}</Label>
                  <Input id={`weight-${row.key}`} type="number" min={0} max={10} step={0.5} className="w-20" value={row.weight} onChange={(e) => change(row.key, { weight: Math.min(10, Math.max(0, Number(e.target.value))) })} data-testid="criterion-weight" />
                </div>
                <div className="flex min-w-52 flex-1 flex-col gap-1">
                  <Label htmlFor={`skills-${row.key}`}>{t("hiring.form.skills")}</Label>
                  <Input id={`skills-${row.key}`} value={row.skillsText} placeholder={t("hiring.form.skillsHint")} onChange={(e) => change(row.key, { skillsText: e.target.value })} data-testid="criterion-skills" />
                </div>
                <Choice label={t("hiring.form.match")} items={matches} value={row.match} onChange={(v) => change(row.key, { match: v })} />
              </div>
              {!row.skillsText.trim() && <p className="text-xs text-muted-foreground">{t("hiring.form.noSkills")}</p>}
            </fieldset>
          ))}
          <Button
            type="button"
            variant="outline"
            className="w-fit"
            disabled={rows.length >= 30}
            onClick={() => setRows([...rows, toRow({ id: `n${nextKey}`, text: "", required: true, skills: [], match: "all", weight: 1, aliases: {} })])}
            data-testid="add-criterion"
          >
            <Plus /> {t("hiring.form.add")}
          </Button>

          <div className="flex flex-wrap items-end gap-4 border-t pt-4 text-sm">
            <div className="flex flex-col gap-1">
              <Label htmlFor="opening-years">{t("hiring.form.years")}</Label>
              <Input id="opening-years" type="number" min={1} max={40} className="w-24" value={minYears} placeholder="-" onChange={(e) => setMinYears(e.target.value)} data-testid="opening-years" />
            </div>
            <Choice label={t("hiring.form.education")} items={levels} value={education} onChange={setEducation} />
            <div className="flex flex-col gap-1">
              <Label htmlFor="opening-portfolio">{t("hiring.form.portfolio")}</Label>
              <Input id="opening-portfolio" type="number" min={0} max={MAX_PORTFOLIO_PERCENT} step={5} className="w-24" value={portfolio} onChange={(e) => setPortfolio(e.target.value)} data-testid="opening-portfolio" />
            </div>
          </div>
          <p className="text-xs text-muted-foreground">{t("hiring.form.portfolioHint")}</p>
        </CardContent>
      </Card>

      {error && (
        <p className="text-sm text-destructive" role="alert" data-testid="opening-error">
          {error}
        </p>
      )}
      <Button type="submit" className="w-fit" disabled={busy !== null || !title.trim() || !rows.some((r) => r.text.trim())} data-testid="opening-save">
        {busy === "save" && <Loader2 className="animate-spin" />} {submitLabel}
      </Button>
    </form>
  );
}

function Choice<T extends string>({ label, items, value, onChange }: { label: string; items: Record<T, string>; value: T; onChange: (value: T) => void }) {
  return (
    <div className="flex flex-col gap-1">
      <span className="text-sm leading-none font-medium">{label}</span>
      <Select items={items} value={value} onValueChange={(v) => v && onChange(v as T)}>
        <SelectTrigger className="min-w-32" aria-label={label}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {(Object.keys(items) as T[]).map((key) => (
            <SelectItem key={key} value={key}>
              {items[key]}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}
