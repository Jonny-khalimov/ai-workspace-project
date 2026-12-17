"use client";

import { EvidenceList } from "@/components/career/evidence";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { type Question, QUESTION_GROUPS } from "@/lib/career/types";
import { useI18n } from "@/lib/i18n";
import { pick } from "@/lib/public-page";

/** Always the LAST section of a page, on both doors. */
export function QuestionsSection({ questions, view }: { questions: Question[]; view: "seeker" | "hiring" }) {
  const { t, locale } = useI18n();
  const ordered = QUESTION_GROUPS.flatMap((group) => questions.filter((q) => q.group === group));
  return (
    <Card data-testid="questions-section">
      <CardHeader>
        <CardTitle>
          <h2 className="text-lg">🎤 {t("career.questions.title", { n: questions.length })}</h2>
        </CardTitle>
        <CardDescription>{t(`career.questions.hint.${view}`)}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-6">
        {QUESTION_GROUPS.map((group) => {
          const items = ordered.filter((q) => q.group === group);
          if (!items.length) return null;
          return (
            <section key={group} className="flex flex-col gap-2" data-testid="question-group" data-group={group}>
              <h3 className="font-semibold">{t(`career.questions.group.${group}`)}</h3>
              {items.map((q) => {
                const n = ordered.indexOf(q) + 1;
                return (
                  <details key={n} className="group rounded-lg border p-3" data-testid="question">
                    <summary className="cursor-pointer leading-relaxed font-medium break-words">
                      {n}. {pick(q.question, locale)}
                    </summary>
                    <dl className="mt-3 flex flex-col gap-3 text-sm leading-relaxed">
                      <Part title={t("career.questions.why")} text={pick(q.why, locale)} />
                      <Part title={t("career.questions.goodAnswer")} text={pick(q.good_answer, locale)} />
                      {q.outline && <Part title={t("career.questions.outline")} text={pick(q.outline, locale)} />}
                      <EvidenceList items={q.evidence} />
                    </dl>
                  </details>
                );
              })}
            </section>
          );
        })}
      </CardContent>
    </Card>
  );
}

function Part({ title, text }: { title: string; text: string }) {
  return (
    <div>
      <dt className="text-xs font-semibold text-muted-foreground">{title}</dt>
      <dd className="break-words whitespace-pre-line">{text}</dd>
    </div>
  );
}
