"use client";

import { CircleAlert, CircleCheck, CircleHelp, CircleX } from "lucide-react";

import { EvidenceList } from "@/components/career/evidence";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import type { MatchResult, RequirementResult } from "@/lib/career/types";
import { useI18n } from "@/lib/i18n";
import { pick } from "@/lib/public-page";
import { cn } from "@/lib/utils";

/** Icon + word + color: a status is never shown by color alone. */
const LOOK: Record<RequirementResult["status"], { icon: typeof CircleCheck; text: string }> = {
  met: { icon: CircleCheck, text: "text-emerald-700 dark:text-emerald-400" },
  weak: { icon: CircleAlert, text: "text-amber-700 dark:text-amber-400" },
  missing: { icon: CircleX, text: "text-red-700 dark:text-red-400" },
  unscored: { icon: CircleHelp, text: "text-muted-foreground" },
};

export const formatScore = (value: number) => String(Math.round(value * 10) / 10);

/** The total, how it was calculated, and the evidence for every requirement. Same numbers on both doors. */
export function MatchSection({ match }: { match: MatchResult }) {
  const { t, locale } = useI18n();
  return (
    <Card data-testid="match-section">
      <CardHeader>
        <CardTitle>
          <h2 className="text-lg">{t("career.match.title")}</h2>
        </CardTitle>
        <CardDescription>{t("career.match.hint")}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-6">
        <p className="flex items-baseline gap-1.5">
          <span className="text-5xl font-bold tabular-nums" data-testid="match-total">
            {formatScore(match.total)}
          </span>
          <span className="text-muted-foreground">/ 100</span>
        </p>

        <div className="flex flex-col gap-4">
          <h3 className="font-semibold">{t("career.match.breakdown")}</h3>
          {match.components.map((c) => (
            <div key={c.id} className="flex flex-col gap-1.5" data-testid="match-component" data-component={c.id}>
              <div className="flex flex-wrap items-baseline justify-between gap-x-3">
                <span className="font-medium">{pick(c.label, locale)}</span>
                <span className="text-sm text-muted-foreground tabular-nums">
                  {t("career.match.formula", { score: formatScore(c.score), weight: formatScore(c.weight * 100), points: formatScore(c.points) })}
                </span>
              </div>
              <div className="h-2 overflow-hidden rounded-full bg-muted" aria-hidden>
                <div className="h-full rounded-full bg-primary" style={{ width: `${Math.min(100, Math.max(0, c.score))}%` }} />
              </div>
              <p className="text-sm text-muted-foreground">{pick(c.detail, locale)}</p>
              {(c.id === "experience" || c.id === "education") && <EvidenceList items={c.evidence} />}
            </div>
          ))}
        </div>

        <div className="flex flex-col gap-3">
          <h3 className="font-semibold">{t("career.match.requirements")}</h3>
          <ul className="flex flex-col divide-y rounded-lg border">
            {match.requirements.map((r) => {
              const look = LOOK[r.status];
              const Icon = look.icon;
              return (
                <li key={r.id} className="flex flex-col gap-1.5 p-3" data-testid="requirement" data-status={r.status}>
                  <div className="flex items-start gap-2">
                    <Icon className={cn("mt-0.5 size-4 shrink-0", look.text)} aria-hidden />
                    <p className="min-w-0 flex-1 leading-relaxed break-words">{r.text}</p>
                    <Badge variant="outline">{t(r.required ? "career.required" : "career.preferred")}</Badge>
                  </div>
                  <div className="flex flex-col gap-1.5 pl-6">
                    <p className="text-sm">
                      <span className={cn("font-medium", look.text)}>{t(`career.match.status.${r.status}`)}</span>
                      <span className="text-muted-foreground"> · {pick(r.note, locale)}</span>
                    </p>
                    <EvidenceList items={r.evidence} />
                  </div>
                </li>
              );
            })}
          </ul>
        </div>
      </CardContent>
    </Card>
  );
}
