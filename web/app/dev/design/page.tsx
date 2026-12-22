import { readFileSync } from "node:fs";
import path from "node:path";

import { CircleAlert, CircleCheck, Info, OctagonAlert } from "lucide-react";
import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { ThemeToggle } from "@/components/theme/theme-toggle";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { contrastRatio, readTokens } from "@/lib/design/contrast";
import { HERO_PAIRS, NON_TEXT_PAIRS, type Pair, TEXT_PAIRS } from "@/lib/design/pairs";
import { cn } from "@/lib/utils";

export const metadata: Metadata = { title: "Design tokens (dev)", robots: { index: false } };

/**
 * /dev/design: every token and base component, light and dark side by side.
 * Development only: a production build answers 404. (Not translated: it is a tool for us.)
 */
export default function DesignPage() {
  if (process.env.NODE_ENV === "production") notFound();

  const css = readFileSync(path.join(process.cwd(), "app/globals.css"), "utf8");
  const light = readTokens(css, ":root");
  const dark = { ...light, ...readTokens(css, ".dark") };

  return (
    <main className="mx-auto flex w-full max-w-7xl flex-col gap-8 p-6">
      <header className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-3xl font-bold">Design tokens</h1>
          <p className="text-muted-foreground">Source: app/globals.css · contrast test: lib/design/contrast.test.ts</p>
        </div>
        <ThemeToggle />
      </header>
      <div className="grid gap-6 xl:grid-cols-2">
        {/* The tokens are CSS variables, so a `.dark` wrapper switches everything inside it. */}
        <Panel name="Light" tokens={light} />
        <div className="dark">
          <Panel name="Dark" tokens={dark} />
        </div>
      </div>
      <div className="grid gap-6 xl:grid-cols-2">
        <ContrastTable title="Landing hero, light" tokens={light} pairs={HERO_PAIRS} />
        <div className="dark">
          <ContrastTable title="Landing hero, dark" tokens={dark} pairs={HERO_PAIRS} />
        </div>
      </div>
    </main>
  );
}

const SURFACES = ["background", "surface", "surface-muted", "surface-hover", "border", "border-strong"];
const TEXTS = ["text-primary", "text-secondary", "text-muted"];
const BRAND = ["brand", "brand-hover", "brand-foreground", "brand-subtle", "brand-subtle-foreground", "focus-ring"];
// Class names written out in full: Tailwind only generates classes it can find in the source.
const STATUS = {
  success: { box: "border-success-border bg-success-subtle text-success-foreground", icon: "text-success" },
  warning: { box: "border-warning-border bg-warning-subtle text-warning-foreground", icon: "text-warning" },
  danger: { box: "border-danger-border bg-danger-subtle text-danger-foreground", icon: "text-danger" },
  info: { box: "border-info-border bg-info-subtle text-info-foreground", icon: "text-info" },
} as const;
const LABELS = ["text-label-blue", "text-label-green", "text-label-violet", "text-label-orange", "text-label-pink", "text-label-cyan", "text-label-red"];
const SERIES = ["bg-series-1", "bg-series-2", "bg-series-3", "bg-series-4", "bg-series-5", "bg-series-6", "bg-series-7", "bg-series-8"];
const TYPE = ["text-2xs", "text-xs", "text-sm", "text-base", "text-lg", "text-xl", "text-2xl", "text-3xl", "text-4xl", "text-5xl"];
const STATUS_ICON = { success: CircleCheck, warning: CircleAlert, danger: OctagonAlert, info: Info };

function Panel({ name, tokens }: { name: string; tokens: Record<string, string> }) {
  return (
    <section className="flex flex-col gap-6 rounded-2xl border bg-background p-6 text-foreground">
      <h2 className="text-2xl font-semibold">{name}</h2>

      <Group title="Surfaces & text">
        <Swatches names={[...SURFACES, ...TEXTS]} tokens={tokens} />
      </Group>
      <Group title="Brand">
        <Swatches names={BRAND} tokens={tokens} />
      </Group>
      <Group title="Status (solid · subtle · border · foreground)">
        <div className="grid gap-2 sm:grid-cols-2">
          {(Object.keys(STATUS) as (keyof typeof STATUS)[]).map((s) => {
            const Icon = STATUS_ICON[s];
            return (
              <p key={s} className={cn("flex items-start gap-2 rounded-lg border p-3 text-sm", STATUS[s].box)}>
                <Icon className={cn("mt-0.5 size-4 shrink-0", STATUS[s].icon)} aria-hidden />
                <span>
                  <b className="capitalize">{s}</b> — 계약서에서 확인이 필요한 항목입니다.
                </span>
              </p>
            );
          })}
        </div>
      </Group>
      <Group title="Labels (speakers, file types)">
        <div className="flex flex-wrap gap-3 text-sm font-medium">
          {LABELS.map((l) => (
            <span key={l} className={l}>
              {l.replace("text-", "")}
            </span>
          ))}
        </div>
      </Group>
      <Group title="Chart series (Step 13 palette)">
        <div className="flex gap-1">
          {SERIES.map((s) => (
            <span key={s} className={cn("h-8 flex-1 rounded-xs", s)} title={`--${s.replace("bg-", "")}: ${tokens[s.replace("bg-", "")]}`} />
          ))}
        </div>
      </Group>

      <Group title="Type scale (Pretendard)">
        <div className="flex flex-col gap-1">
          {TYPE.map((size) => (
            <p key={size} className={size}>
              <span className="inline-block w-24 font-mono text-xs text-muted-foreground">{size}</span> 근거와 함께 답하는 AI · Cited answers
            </p>
          ))}
        </div>
      </Group>
      <Group title="Radius · shadow · spacing">
        <div className="flex flex-wrap items-end gap-4">
          {["rounded-xs", "rounded-sm", "rounded-md", "rounded-lg", "rounded-xl", "rounded-2xl"].map((r) => (
            <div key={r} className={cn("grid size-16 place-items-center border bg-surface text-2xs", r)}>
              {r.replace("rounded-", "")}
            </div>
          ))}
          {["shadow-xs", "shadow-sm", "shadow-md", "shadow-lg"].map((s) => (
            <div key={s} className={cn("grid size-16 place-items-center rounded-lg bg-surface text-2xs", s)}>
              {s.replace("shadow-", "")}
            </div>
          ))}
          {[1, 2, 4, 6, 8].map((n) => (
            <div key={n} className="flex flex-col items-center gap-1 text-2xs text-muted-foreground">
              <span className="block bg-brand" style={{ width: `calc(var(--spacing) * ${n})`, height: `calc(var(--spacing) * ${n})` }} />
              {n * 4}px
            </div>
          ))}
        </div>
      </Group>

      <Group title="Components">
        <div className="flex flex-wrap gap-2">
          <Button>Primary</Button>
          <Button variant="secondary">Secondary</Button>
          <Button variant="outline">Outline</Button>
          <Button variant="ghost">Ghost</Button>
          <Button variant="destructive">Delete</Button>
          <Button variant="link">Link</Button>
          <Button disabled>Disabled</Button>
        </div>
        <div className="flex flex-wrap gap-2">
          <Badge>Default</Badge>
          <Badge variant="secondary">Secondary</Badge>
          <Badge variant="outline">Outline</Badge>
          <Badge variant="success">안전</Badge>
          <Badge variant="warning">주의</Badge>
          <Badge variant="destructive">위험</Badge>
          <Badge variant="info">정보</Badge>
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`input-${name}`}>보증금</Label>
            <Input id={`input-${name}`} placeholder="예: 2억 5천만 원" />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`invalid-${name}`}>잘못된 값</Label>
            <Input id={`invalid-${name}`} aria-invalid defaultValue="abc" />
          </div>
          <Label className="flex items-center gap-2">
            <Checkbox defaultChecked /> 개인정보 가리기
          </Label>
        </div>
        <Tabs defaultValue="a">
          <TabsList>
            <TabsTrigger value="a">회의록</TabsTrigger>
            <TabsTrigger value="b">할 일</TabsTrigger>
          </TabsList>
          <TabsContent value="a" className="pt-2 text-muted-foreground">
            Tab content
          </TabsContent>
        </Tabs>
        <Card>
          <CardHeader>
            <CardTitle>Card title</CardTitle>
            <CardDescription>Card description in muted text.</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-2">
            <Skeleton className="h-4 w-2/3" />
            <Skeleton className="h-4 w-1/2" />
          </CardContent>
        </Card>
      </Group>

      <ContrastTable title="Contrast (WCAG 2.2 AA)" tokens={tokens} pairs={[...TEXT_PAIRS, ...NON_TEXT_PAIRS]} />
    </section>
  );
}

function Group({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-3">
      <h3 className="text-sm font-semibold text-muted-foreground">{title}</h3>
      {children}
    </div>
  );
}

function Swatches({ names, tokens }: { names: string[]; tokens: Record<string, string> }) {
  return (
    <div className="grid grid-cols-3 gap-2 sm:grid-cols-5">
      {names.map((n) => (
        <div key={n} className="flex flex-col gap-1 text-2xs">
          {/* The swatch colour is the token itself (dynamic per name), so it stays an inline style. */}
          <span className="h-10 rounded-md border" style={{ background: `var(--${n})` }} />
          <span className="font-medium">{n}</span>
          <span className="font-mono text-muted-foreground">{tokens[n]}</span>
        </div>
      ))}
    </div>
  );
}

function ContrastTable({ title, tokens, pairs }: { title: string; tokens: Record<string, string>; pairs: Pair[] }) {
  return (
    <details className="rounded-xl border bg-surface p-4 text-sm">
      <summary className="cursor-pointer font-semibold">{title}</summary>
      <table className="mt-3 w-full text-left text-xs">
        <thead className="text-muted-foreground">
          <tr>
            <th className="py-1">Text / part</th>
            <th>On</th>
            <th className="text-right">Ratio</th>
            <th className="text-right">Min</th>
          </tr>
        </thead>
        <tbody>
          {pairs.map(({ fg, bg, min }) => {
            const ratio = contrastRatio(tokens[fg], tokens[bg]);
            return (
              <tr key={`${fg}/${bg}`} className="border-t">
                <td className="py-1 font-mono">{fg}</td>
                <td className="font-mono">{bg}</td>
                <td className={cn("text-right tabular-nums", ratio >= min ? "text-success-foreground" : "text-danger-foreground")}>{ratio.toFixed(2)}</td>
                <td className="text-right tabular-nums">{min}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </details>
  );
}
