"use client";

import { Loader2, Plus, Trash2 } from "lucide-react";
import { type ReactNode, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { type MessageKey, useI18n } from "@/lib/i18n";
import { formatWon, parseAmount } from "@/lib/lease/format";
import type { Clause, ContractFacts, Encumbrance, Facts, Meta, Mortgage, RegistryFacts } from "@/lib/lease/types";
import { cn } from "@/lib/utils";

type Kind = "text" | "won" | "date" | "area" | "lease_type" | "building_type";
type FieldName = Exclude<keyof ContractFacts, "clauses">;

const FIELDS: [FieldName, Kind][] = [
  ["lease_type", "lease_type"],
  ["building_type", "building_type"],
  ["address", "text"],
  ["area_m2", "area"],
  ["structure", "text"],
  ["deposit", "won"],
  ["monthly_rent", "won"],
  ["down_payment", "won"],
  ["down_payment_date", "date"],
  ["interim_payment", "won"],
  ["interim_date", "date"],
  ["balance", "won"],
  ["balance_date", "date"],
  ["start_date", "date"],
  ["end_date", "date"],
  ["landlord", "text"],
  ["tenant", "text"],
  ["agent", "text"],
];
const LEASE_TYPES = ["jeonse", "wolse", "banjeonse"] as const;
const BUILDING_TYPES = ["apartment", "villa", "officetel", "detached", "other"] as const;
const ENCUMBRANCE_KINDS = [
  "seizure", "provisional_seizure", "injunction", "trust", "auction", "provisional_registration", "tenant_registration", "other",
] as const;

const SELECT = "h-10 w-full rounded-lg border border-input bg-background px-2.5 text-base outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 sm:text-sm";
const AREA = "w-full rounded-lg border border-input bg-transparent px-2.5 py-2 text-base outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 sm:text-sm";
const INPUT = "h-10";
const WIDE = new Set<string>(["address"]);

/** Set a value the user typed: it counts as "edited", whatever the model thought about it. */
const edited = (meta: Meta, name: string): Meta => ({ ...meta, [name]: { state: "edited", page: meta[name]?.page ?? null } });

/**
 * Human-in-the-loop: the vision model can misread a number, and one wrong zero changes the result.
 * So nothing is analyzed before the user has compared the values with the contract. The same form
 * is on the report page ("edit and check again").
 */
export function FactsForm({
  initial,
  needsReview,
  mode,
  busy,
  onSubmit,
}: {
  initial: Facts;
  /** "contract.deposit", "registry.issue_date", ... */
  needsReview: string[];
  mode: "confirm" | "rerun";
  busy: boolean;
  onSubmit: (facts: Facts) => void;
}) {
  const { t, locale } = useI18n();
  const [facts, setFacts] = useState(initial);
  const [confirmed, setConfirmed] = useState(mode === "rerun");
  const { contract, contract_meta, registry, registry_meta } = facts;

  const setContract = <K extends keyof ContractFacts>(name: K, value: ContractFacts[K]) =>
    setFacts((f) => ({ ...f, contract: { ...f.contract, [name]: value }, contract_meta: edited(f.contract_meta, name) }));
  const setRegistry = <K extends keyof RegistryFacts>(name: K, value: RegistryFacts[K]) =>
    setFacts((f) => ({
      ...f,
      registry: f.registry && { ...f.registry, [name]: value },
      registry_meta: edited(f.registry_meta, name),
    }));

  const open = needsReview.filter((key) => {
    const [part, name] = key.split(".");
    return (part === "contract" ? contract_meta : registry_meta)[name]?.state !== "edited";
  });
  const marked = (key: string) => open.includes(key);

  function control(name: FieldName, kind: Kind): ReactNode {
    const id = `lease-${name}`;
    const value = contract[name];
    if (kind === "won") return <WonInput id={id} value={value as number | null} onChange={(v) => setContract(name, v)} />;
    if (kind === "area") return <AreaInput id={id} value={value as number | null} onChange={(v) => setContract(name, v)} />;
    if (kind === "lease_type" || kind === "building_type") {
      const options = kind === "lease_type" ? LEASE_TYPES : BUILDING_TYPES;
      const group = kind === "lease_type" ? "leaseTypes" : "buildingTypes";
      return (
        <select id={id} className={SELECT} value={value ?? ""} onChange={(e) => setContract(name, (e.target.value || null) as never)}>
          <option value="">{t("lease.review.unset")}</option>
          {options.map((o) => (
            <option key={o} value={o}>
              {t(`lease.${group}.${o}` as MessageKey)}
            </option>
          ))}
        </select>
      );
    }
    return (
      <Input
        id={id}
        className={INPUT}
        type={kind === "date" ? "date" : "text"}
        maxLength={kind === "text" ? 200 : undefined}
        value={value ?? ""}
        onChange={(e) => setContract(name, (e.target.value || null) as never)}
      />
    );
  }

  return (
    <form
      className="flex flex-col gap-4"
      onSubmit={(e) => {
        e.preventDefault();
        const clauses = contract.clauses.filter((c) => c.text.trim());
        const owners = registry?.owners.map((o) => o.trim()).filter(Boolean) ?? [];
        onSubmit({ ...facts, contract: { ...contract, clauses }, registry: registry && { ...registry, owners } });
      }}
      data-testid={`facts-form-${mode}`}
    >
      {open.length > 0 && (
        <p className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-950 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-100" data-testid="needs-review">
          {t("lease.review.needs", { n: open.length })}
        </p>
      )}

      <Card>
        <CardHeader>
          <CardTitle>{t("lease.review.contract")}</CardTitle>
        </CardHeader>
        <CardContent className="grid gap-4 sm:grid-cols-2">
          {FIELDS.map(([name, kind]) => {
            const amount = kind === "won" ? (contract[name] as number | null) : null;
            return (
              <Field
                key={name}
                id={`lease-${name}`}
                label={t(`lease.fields.${name}`)}
                meta={contract_meta[name]}
                marked={marked(`contract.${name}`)}
                className={WIDE.has(name) ? "sm:col-span-2" : undefined}
                hint={amount ? formatWon(amount, locale) : undefined}
              >
                {control(name, kind)}
              </Field>
            );
          })}
        </CardContent>
      </Card>

      <Card className={cn(marked("contract.clauses") && "ring-2 ring-amber-400")}>
        <CardHeader>
          <CardTitle>{t("lease.review.clauses")}</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          {contract.clauses.length === 0 && <p className="text-muted-foreground">{t("lease.review.noClauses")}</p>}
          <ClauseList clauses={contract.clauses} onChange={(clauses) => setContract("clauses", clauses)} />
        </CardContent>
      </Card>

      {registry && (
        <Card>
          <CardHeader>
            <CardTitle>{t("lease.review.registry")}</CardTitle>
          </CardHeader>
          <CardContent className="grid gap-4 sm:grid-cols-2">
            <Field id="registry-owners" label={t("lease.review.owners")} meta={registry_meta.owners} marked={marked("registry.owners")}>
              <Input id="registry-owners" className={INPUT} value={registry.owners.join(",")} onChange={(e) => setRegistry("owners", e.target.value ? e.target.value.split(",") : [])} />
            </Field>
            <Field id="registry-issue" label={t("lease.review.issueDate")} meta={registry_meta.issue_date} marked={marked("registry.issue_date")}>
              <Input id="registry-issue" className={INPUT} type="date" value={registry.issue_date ?? ""} onChange={(e) => setRegistry("issue_date", e.target.value || null)} />
            </Field>
            <Field id="registry-address" label={t("lease.review.registryAddress")} meta={registry_meta.address} marked={marked("registry.address")} className="sm:col-span-2">
              <Input id="registry-address" className={INPUT} maxLength={200} value={registry.address ?? ""} onChange={(e) => setRegistry("address", e.target.value || null)} />
            </Field>
            <RowList<Encumbrance>
              title={t("lease.review.encumbrances")}
              marked={marked("registry.encumbrances")}
              rows={registry.encumbrances}
              onChange={(rows) => setRegistry("encumbrances", rows)}
              empty={{ kind: "seizure", registered_on: null, cancelled: false, page: null }}
              render={(row, set) => (
                <select className={SELECT} aria-label={t("lease.review.encumbrances")} value={row.kind} onChange={(e) => set({ kind: e.target.value as Encumbrance["kind"] })}>
                  {ENCUMBRANCE_KINDS.map((k) => (
                    <option key={k} value={k}>
                      {t(`lease.encumbranceKinds.${k}`)}
                    </option>
                  ))}
                </select>
              )}
            />
            <RowList<Mortgage>
              title={t("lease.review.mortgages")}
              marked={marked("registry.mortgages")}
              rows={registry.mortgages}
              onChange={(rows) => setRegistry("mortgages", rows)}
              empty={{ max_claim: null, registered_on: null, cancelled: false, page: null }}
              render={(row, set) => (
                <div className="flex flex-col gap-1">
                  <WonInput label={t("lease.review.maxClaim")} value={row.max_claim} onChange={(v) => set({ max_claim: v })} />
                  {row.max_claim ? <span className="text-xs text-muted-foreground">{formatWon(row.max_claim, locale)}</span> : null}
                </div>
              )}
            />
          </CardContent>
        </Card>
      )}

      {mode === "confirm" && (
        <label className="flex items-start gap-3 rounded-xl border p-4 text-sm">
          <Checkbox className="mt-0.5 size-5" checked={confirmed} onCheckedChange={(v) => setConfirmed(v === true)} data-testid="lease-confirm" />
          {t("lease.review.confirm")}
        </label>
      )}
      <Button type="submit" className="h-12 text-base" disabled={busy || !confirmed} data-testid="lease-check">
        {busy && <Loader2 className="animate-spin" />}
        {busy ? t("lease.review.checking") : t(mode === "confirm" ? "lease.review.submit" : "lease.review.rerun")}
      </Button>
    </form>
  );
}

function Field({
  id,
  label,
  meta,
  marked,
  hint,
  className,
  children,
}: {
  id: string;
  label: string;
  meta: Meta[string] | undefined;
  marked: boolean;
  hint?: string;
  className?: string;
  children: ReactNode;
}) {
  const { t } = useI18n();
  const state = meta?.state;
  return (
    <div className={cn("flex flex-col gap-1.5", marked && "rounded-lg bg-amber-50 p-2 ring-2 ring-amber-400 dark:bg-amber-950/40", className)} data-marked={marked}>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <label htmlFor={id} className="text-sm font-medium">
          {label}
        </label>
        {state === "edited" && <Badge variant="secondary">{t("lease.review.edited")}</Badge>}
        {marked && (state === "missing" || state === "low") && <Badge variant="outline">{t(`lease.review.${state}`)}</Badge>}
        {meta?.page && <span className="text-xs text-muted-foreground">{t("lease.review.page", { n: meta.page })}</span>}
      </div>
      {children}
      {hint && <span className="text-xs text-muted-foreground">{hint}</span>}
    </div>
  );
}

function WonInput({ id, label, value, onChange }: { id?: string; label?: string; value: number | null; onChange: (v: number | null) => void }) {
  const { t } = useI18n();
  return (
    <div className="flex items-center gap-2">
      <Input id={id} aria-label={label} className={cn(INPUT, "tabular-nums")} inputMode="numeric" value={value?.toLocaleString("en-US") ?? ""} onChange={(e) => onChange(parseAmount(e.target.value))} />
      <span className="text-sm text-muted-foreground">{t("lease.review.won")}</span>
    </div>
  );
}

/** Keeps the typed text ("59." while typing 59.9); the fact is the parsed number. */
function AreaInput({ id, value, onChange }: { id: string; value: number | null; onChange: (v: number | null) => void }) {
  const [text, setText] = useState(value === null ? "" : String(value));
  return (
    <Input
      id={id}
      className={cn(INPUT, "tabular-nums")}
      inputMode="decimal"
      value={text}
      onChange={(e) => {
        const next = e.target.value.replace(/[^\d.]/g, "").slice(0, 8);
        const parsed = Number.parseFloat(next);
        setText(next);
        onChange(parsed > 0 && parsed <= 10_000 ? parsed : null);
      }}
    />
  );
}

function ClauseList({ clauses, onChange }: { clauses: Clause[]; onChange: (clauses: Clause[]) => void }) {
  const { t, locale } = useI18n();
  return (
    <>
      {clauses.map((clause, i) => (
        <div key={i} className="flex flex-col gap-1">
          <div className="flex items-center justify-between">
            <label htmlFor={`clause-${i}`} className="text-sm font-medium">
              {t("lease.review.clause", { n: i + 1 })}{" "}
              {clause.page && <span className="text-xs font-normal text-muted-foreground">{t("lease.review.page", { n: clause.page })}</span>}
            </label>
            <Button type="button" size="icon-sm" variant="ghost" aria-label={t("lease.review.remove")} onClick={() => onChange(clauses.filter((_, j) => j !== i))}>
              <Trash2 />
            </Button>
          </div>
          <textarea
            id={`clause-${i}`}
            className={AREA}
            rows={3}
            maxLength={1000}
            value={clause.text}
            // The translation belongs to the old text, so an edit removes it.
            onChange={(e) => onChange(clauses.map((c, j) => (j === i ? { ...c, text: e.target.value, text_en: null } : c)))}
          />
          {locale === "en" && clause.text_en && <p className="text-xs text-muted-foreground">{clause.text_en}</p>}
        </div>
      ))}
      <Button type="button" variant="outline" className="w-fit" disabled={clauses.length >= 40} onClick={() => onChange([...clauses, { text: "", text_en: null, page: null, flagged: false }])}>
        <Plus /> {t("lease.review.addClause")}
      </Button>
    </>
  );
}

/** Registry entries: one extra control per kind of row, then the date, "cancelled" and delete. */
function RowList<T extends { registered_on: string | null; cancelled: boolean }>({
  title,
  marked,
  rows,
  empty,
  render,
  onChange,
}: {
  title: string;
  marked: boolean;
  rows: T[];
  empty: T;
  render: (row: T, set: (change: Partial<T>) => void) => ReactNode;
  onChange: (rows: T[]) => void;
}) {
  const { t } = useI18n();
  return (
    <fieldset className={cn("flex flex-col gap-3 rounded-lg border p-3 sm:col-span-2", marked && "ring-2 ring-amber-400")}>
      <legend className="px-1 text-sm font-medium">{title}</legend>
      {rows.length === 0 && <p className="text-sm text-muted-foreground">{t("lease.review.none")}</p>}
      {rows.map((row, i) => {
        const set = (change: Partial<T>) => onChange(rows.map((r, j) => (j === i ? { ...r, ...change } : r)));
        return (
          <div key={i} className="grid gap-2 border-b pb-3 last:border-0 last:pb-0 sm:grid-cols-[1fr_10rem_auto_auto] sm:items-center">
            {render(row, set)}
            <Input className={INPUT} type="date" aria-label={t("lease.review.registeredOn")} value={row.registered_on ?? ""} onChange={(e) => set({ registered_on: e.target.value || null } as Partial<T>)} />
            <label className="flex items-center gap-2 text-sm">
              <Checkbox checked={row.cancelled} onCheckedChange={(v) => set({ cancelled: v === true } as Partial<T>)} /> {t("lease.review.cancelled")}
            </label>
            <Button type="button" size="icon-sm" variant="ghost" aria-label={t("lease.review.remove")} onClick={() => onChange(rows.filter((_, j) => j !== i))}>
              <Trash2 />
            </Button>
          </div>
        );
      })}
      <Button type="button" variant="outline" size="sm" className="w-fit" disabled={rows.length >= 30} onClick={() => onChange([...rows, empty])}>
        <Plus /> {t("lease.review.add")}
      </Button>
    </fieldset>
  );
}
