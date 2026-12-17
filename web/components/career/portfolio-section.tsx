"use client";

import { CircleCheck, CircleDashed, CircleHelp, CircleX, ExternalLink, Star } from "lucide-react";

import { EvidenceList } from "@/components/career/evidence";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import type { Point, PortfolioReview, ProjectReview } from "@/lib/career/types";
import { useI18n } from "@/lib/i18n";
import { pick } from "@/lib/public-page";
import { cn } from "@/lib/utils";

const SIGNAL = {
  good: { icon: CircleCheck, text: "text-emerald-700 dark:text-emerald-400" },
  partial: { icon: CircleDashed, text: "text-amber-700 dark:text-amber-400" },
  missing: { icon: CircleX, text: "text-red-700 dark:text-red-400" },
  unknown: { icon: CircleHelp, text: "text-muted-foreground" },
} as const;

/** The same rubric and the same evidence for job seekers and for HR (there without addresses: blind mode). */
export function PortfolioSection({ review }: { review: PortfolioReview }) {
  const { t, locale } = useI18n();
  return (
    <Card data-testid="portfolio-section">
      <CardHeader>
        <CardTitle>
          <h2 className="text-lg">{t("career.portfolio.title")}</h2>
        </CardTitle>
        <CardDescription>{pick(review.limit_note, locale)}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-6">
        <p className="leading-relaxed">{pick(review.summary, locale)}</p>
        {review.rating !== null && (
          <p className="text-sm text-muted-foreground" data-testid="portfolio-rating">
            {t("career.portfolio.rating", { n: review.rating.toFixed(1) })}
          </p>
        )}
        <Points title={t("career.portfolio.recommendations")} points={review.recommendations} ordered testId="recommendations" />
        <div className="grid gap-6 sm:grid-cols-2">
          <Points title={t("career.portfolio.strengths")} points={review.strengths} testId="portfolio-strengths" />
          <Points title={t("career.portfolio.improvements")} points={review.improvements} testId="portfolio-improvements" />
        </div>
        {review.projects.map((project) => (
          <ProjectCard key={project.id} project={project} />
        ))}
        {review.coverage.length > 0 && (
          <div className="flex flex-col gap-2 text-sm" data-testid="portfolio-coverage">
            <h3 className="font-semibold">{t("career.portfolio.coverage")}</h3>
            <ul className="flex flex-col gap-1.5">
              {review.coverage.map((c, i) => (
                <li key={i} className="flex flex-wrap items-baseline gap-x-2">
                  <Badge variant={c.status === "read" ? "outline" : "secondary"}>{t(`career.portfolio.covered.${c.status}`)}</Badge>
                  <span className="break-all">{c.label}</span>
                  <span className="text-muted-foreground">{pick(c.reason, locale)}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function Points({ title, points, ordered = false, testId }: { title: string; points: Point[]; ordered?: boolean; testId: string }) {
  const { locale } = useI18n();
  if (!points.length) return null;
  const List = ordered ? "ol" : "ul";
  return (
    <div className="flex flex-col gap-2" data-testid={testId}>
      <h3 className="font-semibold">{title}</h3>
      <List className={cn("flex flex-col gap-2 pl-5 leading-relaxed", ordered ? "list-decimal" : "list-disc")}>
        {points.map((p, i) => (
          <li key={i}>
            <p className="break-words">{pick(p.text, locale)}</p>
            <EvidenceList items={p.evidence} max={2} />
          </li>
        ))}
      </List>
    </div>
  );
}

function ProjectCard({ project }: { project: ProjectReview }) {
  const { t, locale } = useI18n();
  return (
    <article className="flex flex-col gap-4 rounded-xl border p-4" data-testid="portfolio-project" data-kind={project.kind}>
      <div className="flex flex-col gap-1.5">
        <h3 className="text-base font-semibold break-words">
          {project.url ? (
            <a href={project.url} target="_blank" rel="noreferrer nofollow" className="inline-flex items-center gap-1.5 underline underline-offset-4">
              {project.title} <ExternalLink className="size-3.5 shrink-0" aria-hidden />
            </a>
          ) : (
            project.title
          )}
        </h3>
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge variant="secondary">{t(`career.portfolio.kind.${project.kind}`)}</Badge>
          {project.languages.slice(0, 5).map((language) => (
            <Badge key={language} variant="outline">
              {language}
            </Badge>
          ))}
          {project.stars !== null && (
            <span className="inline-flex items-center gap-1 text-xs text-muted-foreground" title={t("career.portfolio.starsHint")}>
              <Star className="size-3" aria-hidden /> {project.stars} ({t("career.portfolio.starsHint")})
            </span>
          )}
        </div>
      </div>

      <dl className="flex flex-col gap-3">
        {project.scores.map((s) => (
          <div key={s.criterion} className="flex flex-col gap-1" data-testid="rubric-score" data-criterion={s.criterion}>
            <dt className="flex flex-wrap items-center justify-between gap-2 text-sm font-medium">
              {t(`career.portfolio.criterion.${s.criterion}`)}
              <span className="inline-flex items-center gap-2">
                <span className="inline-flex gap-0.5" aria-hidden>
                  {[1, 2, 3, 4, 5].map((n) => (
                    <span key={n} className={cn("h-2 w-4 rounded-sm", n <= s.score ? "bg-primary" : "bg-muted")} />
                  ))}
                </span>
                <span className="tabular-nums">{s.score}/5</span>
              </span>
            </dt>
            <dd className="flex flex-col gap-1 text-sm text-muted-foreground">
              <p className="break-words">{pick(s.comment, locale)}</p>
              <EvidenceList items={s.evidence} max={2} />
            </dd>
          </div>
        ))}
      </dl>

      <details className="text-sm">
        <summary className="cursor-pointer font-medium">{t("career.portfolio.signals")}</summary>
        <ul className="mt-2 flex flex-col gap-2">
          {project.signals.map((s) => {
            const look = SIGNAL[s.status];
            const Icon = look.icon;
            return (
              <li key={s.id} className="flex gap-2" data-testid="signal" data-signal={s.id} data-status={s.status}>
                <Icon className={cn("mt-0.5 size-4 shrink-0", look.text)} aria-label={t(`career.portfolio.signal.${s.status}`)} />
                <div className="min-w-0">
                  <p className="break-words">{pick(s.note, locale)}</p>
                  <EvidenceList items={s.evidence} max={2} />
                </div>
              </li>
            );
          })}
        </ul>
      </details>
    </article>
  );
}
