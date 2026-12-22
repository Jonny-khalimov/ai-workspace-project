import { ArrowUp, Check, CircleAlert, FileText, Sparkles } from "lucide-react";
import type { ReactNode } from "react";

import { T } from "@/components/site/t";
import { Badge } from "@/components/ui/badge";
import type { MessageKey } from "@/lib/i18n";
import { cn } from "@/lib/utils";

/**
 * Small, real-looking previews of each product, built from our own tokens with fake demo data.
 * Server Components: plain HTML + CSS, no images and no JavaScript, so LCP is not affected.
 * They are decorative (aria-hidden): the card's title and text already say what the product does.
 */
export type PreviewKey = "documents" | "meetings" | "lease" | "career" | "hiring";

export function ProductPreview({ product, className }: { product: PreviewKey; className?: string }) {
  const Body = PREVIEWS[product];
  return (
    <div
      className={cn("mt-auto overflow-hidden rounded-xl border bg-background p-3 text-xs select-none", className)}
      aria-hidden
      data-testid={`preview-${product}`}
    >
      <Body />
    </div>
  );
}

const PREVIEWS: Record<PreviewKey, () => ReactNode> = { documents: Documents, meetings: Meetings, lease: Lease, career: Career, hiring: Hiring };

/** Citation chip, same look as the real one in the chat. */
function Chip({ n }: { n: number }) {
  return (
    <span className="mx-0.5 inline-flex h-4 min-w-4 -translate-y-px items-center justify-center rounded bg-brand-subtle px-1 align-middle text-2xs font-semibold text-brand-subtle-foreground">
      {n}
    </span>
  );
}

function Documents() {
  return (
    <div className="flex flex-1 flex-col gap-3">
      <p className="ml-auto max-w-[80%] rounded-2xl rounded-br-sm bg-brand px-3 py-2 text-brand-foreground">
        <T k="landing.products.preview.documents.question" />
      </p>
      <div className="flex gap-2">
        <span className="grid size-6 shrink-0 place-items-center rounded-full bg-brand-subtle text-brand-subtle-foreground">
          <Sparkles className="size-3.5" />
        </span>
        <div className="flex flex-col gap-2 rounded-2xl rounded-tl-sm border bg-surface px-3 py-2 leading-relaxed">
          <p>
            <T k="landing.products.preview.documents.answer" />
            <Chip n={1} />. <T k="landing.products.preview.documents.answer2" />
            <Chip n={2} />.
          </p>
          <p className="flex items-center gap-1.5 border-t pt-2 text-muted-foreground">
            <FileText className="size-3.5 shrink-0 text-label-red" />
            <T k="landing.products.preview.documents.source" />
          </p>
        </div>
      </div>
      <div className="mt-auto flex items-center justify-between rounded-xl border bg-surface px-3 py-2 text-muted-foreground">
        <T k="landing.products.preview.documents.input" />
        <span className="grid size-6 place-items-center rounded-md bg-brand text-brand-foreground">
          <ArrowUp className="size-3.5" />
        </span>
      </div>
    </div>
  );
}

function Meetings() {
  const tasks: { task: MessageKey; owner: MessageKey; due: MessageKey; done: boolean }[] = [
    { task: "landing.products.preview.meetings.task1", owner: "landing.products.preview.meetings.owner1", due: "landing.products.preview.meetings.due1", done: true },
    { task: "landing.products.preview.meetings.task2", owner: "landing.products.preview.meetings.owner2", due: "landing.products.preview.meetings.due2", done: false },
  ];
  return (
    <div className="flex flex-col gap-2">
      <p className="font-semibold">
        <T k="landing.products.preview.meetings.title" />
      </p>
      <p className="rounded-md bg-brand-subtle px-2 py-1 text-brand-subtle-foreground">
        <T k="landing.products.preview.meetings.decision" />
      </p>
      <ul className="flex flex-col gap-1.5">
        {tasks.map(({ task, owner, due, done }) => (
          <li key={task} className="flex items-center gap-2">
            <span className={cn("grid size-3.5 shrink-0 place-items-center rounded-sm border", done && "border-success bg-success text-brand-foreground")}>
              {done && <Check className="size-2.5" />}
            </span>
            <span className={cn("flex-1 truncate", done && "text-muted-foreground line-through")}>
              <T k={task} />
            </span>
            <span className="grid size-5 shrink-0 place-items-center rounded-full bg-surface-hover text-2xs font-semibold">
              <T k={owner} />
            </span>
            <span className="shrink-0 text-right whitespace-nowrap text-muted-foreground">
              <T k={due} />
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Lease() {
  const ratio = 82;
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-baseline justify-between">
        <span className="font-medium">
          <T k="landing.products.preview.lease.ratio" />
        </span>
        <span className="flex items-center gap-1.5">
          <span className="text-lg font-bold tabular-nums">{ratio}%</span>
          <Badge variant="warning">
            <CircleAlert />
            <T k="landing.products.preview.lease.caution" />
          </Badge>
        </span>
      </div>
      {/* A gauge: green up to 70%, amber to 90%, red above. The marker shows this contract. */}
      <div className="relative pt-1">
        <div className="flex h-2 overflow-hidden rounded-full">
          <span className="w-[70%] bg-success" />
          <span className="w-[20%] bg-warning" />
          <span className="w-[10%] bg-danger" />
        </div>
        <span className="absolute top-0 left-[82%] h-4 w-1 -translate-x-1/2 rounded-full bg-foreground ring-2 ring-background" />
      </div>
      <div className="flex justify-between text-muted-foreground">
        <span>
          <T k="landing.products.preview.lease.scaleLow" />
        </span>
        <span>
          <T k="landing.products.preview.lease.scaleHigh" />
        </span>
      </div>
      <p className="text-muted-foreground">
        <T k="landing.products.preview.lease.note" />
      </p>
    </div>
  );
}

function Career() {
  return (
    <div className="flex items-center gap-4">
      <div className="grid size-16 shrink-0 place-items-center rounded-full border-4 border-brand bg-brand-subtle text-center">
        <span className="leading-tight">
          <span className="block text-lg font-bold text-brand-subtle-foreground tabular-nums">78</span>
          <span className="block text-2xs text-muted-foreground">
            <T k="landing.products.preview.career.score" />
          </span>
        </span>
      </div>
      <div className="flex flex-col gap-1.5">
        <div className="flex flex-wrap gap-1">
          <Badge variant="success">React</Badge>
          <Badge variant="success">TypeScript</Badge>
          <Badge variant="success">FastAPI</Badge>
        </div>
        <div className="flex flex-wrap gap-1">
          <Badge variant="warning">Kubernetes</Badge>
          <Badge variant="warning">GraphQL</Badge>
        </div>
        <p className="text-muted-foreground">
          <T k="landing.products.preview.career.matched" /> 3 · <T k="landing.products.preview.career.missing" /> 2
        </p>
      </div>
    </div>
  );
}

function Hiring() {
  const rows: { n: string; score: number; stage: MessageKey; tone: "success" | "info" }[] = [
    { n: "A", score: 86, stage: "landing.products.preview.hiring.screen", tone: "success" },
    { n: "B", score: 74, stage: "landing.products.preview.hiring.review", tone: "info" },
  ];
  return (
    <div className="flex flex-col gap-2">
      <table className="w-full text-left">
        <thead className="text-muted-foreground">
          <tr className="border-b">
            <th className="pb-1 font-medium">#</th>
            <th className="pb-1 font-medium">
              <T k="landing.products.preview.hiring.score" />
            </th>
            <th className="pb-1 font-medium">
              <T k="landing.products.preview.hiring.stage" />
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map(({ n, score, stage, tone }) => (
            <tr key={n} className="border-b last:border-0">
              <td className="py-1.5">
                <T k="landing.products.preview.hiring.applicant" params={{ n }} />
              </td>
              <td className="py-1.5 font-semibold tabular-nums">{score}</td>
              <td className="py-1.5">
                <Badge variant={tone}>
                  <T k={stage} />
                </Badge>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="flex items-center gap-1.5 text-muted-foreground">
        <span className="h-2 w-10 rounded-full bg-redact" />
        <T k="landing.products.preview.hiring.blind" />
      </p>
    </div>
  );
}
