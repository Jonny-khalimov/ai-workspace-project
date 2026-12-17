"use client";

import { ChevronDown, Loader2, TriangleAlert } from "lucide-react";
import Link from "next/link";
import { Fragment, useState } from "react";

import { EvidenceList } from "@/components/career/evidence";
import { formatScore } from "@/components/career/match-section";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import type { Requirement } from "@/lib/career/types";
import type { ApplicantRow } from "@/lib/hiring";
import { useI18n } from "@/lib/i18n";
import { pick } from "@/lib/public-page";
import { cn } from "@/lib/utils";
import { useWorkspace } from "@/lib/workspace";

const COLUMNS = ["required", "preferred", "experience", "education", "portfolio"] as const;

/** Best score first, and there is no other order: no sorting or filtering, so nobody can rank by anything else. */
export function Ranking({ applicants, criteria }: { applicants: ApplicantRow[]; criteria: Requirement[] }) {
  const { t, locale } = useI18n();
  const { withTeam } = useWorkspace();
  const [expanded, setExpanded] = useState<string | null>(null);
  const columns = COLUMNS.filter((id) => applicants.some((a) => a.match.components.some((c) => c.id === id)));

  return (
    <Card data-testid="ranking">
      <CardHeader>
        <CardTitle>
          <h2>{t("hiring.ranking.title")}</h2>
        </CardTitle>
        <CardDescription>{t("hiring.ranking.hint")}</CardDescription>
      </CardHeader>
      <CardContent>
        {applicants.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("hiring.ranking.empty")}</p>
        ) : (
          <div className="overflow-x-auto rounded-lg border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-10">#</TableHead>
                  <TableHead>{t("hiring.ranking.applicant")}</TableHead>
                  <TableHead>{t("hiring.ranking.total")}</TableHead>
                  {columns.map((id) => (
                    <TableHead key={id}>{t(`hiring.ranking.${id}`)}</TableHead>
                  ))}
                  <TableHead>
                    <span className="sr-only">{t("hiring.ranking.evidence")}</span>
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {applicants.map((a, i) => {
                  const open = expanded === a.id;
                  // Equal scores share a rank.
                  const rank = applicants.findIndex((other) => other.total === a.total) + 1;
                  return (
                    <Fragment key={a.id}>
                      <TableRow data-testid="applicant-row" data-status={a.status} data-total={a.total} data-index={i}>
                        <TableCell className="tabular-nums">{rank}</TableCell>
                        <TableCell>
                          <div className="flex flex-wrap items-center gap-2">
                            <Link href={withTeam(`/workspace/hiring/applicants/${a.id}`)} className="font-medium hover:underline" data-testid="applicant-link">
                              {t("hiring.applicant", { n: a.number })}
                            </Link>
                            {a.status === "processing" && (
                              <Badge variant="secondary">
                                <Loader2 className="animate-spin" /> {t("hiring.applicantStatus.processing")}
                              </Badge>
                            )}
                            {a.status === "failed" && <Badge variant="destructive">{t("hiring.applicantStatus.failed")}</Badge>}
                            {a.injection_flagged && (
                              <span title={t("hiring.injection")}>
                                <TriangleAlert className="size-4 text-amber-600" aria-label={t("hiring.injection")} />
                              </span>
                            )}
                          </div>
                        </TableCell>
                        <TableCell className="text-base font-semibold tabular-nums">{formatScore(a.total)}</TableCell>
                        {columns.map((id) => {
                          const part = a.match.components.find((c) => c.id === id);
                          return (
                            <TableCell key={id} className="text-muted-foreground tabular-nums">
                              {part ? formatScore(part.score) : "-"}
                            </TableCell>
                          );
                        })}
                        <TableCell className="text-right">
                          <Button variant="ghost" size="sm" aria-expanded={open} onClick={() => setExpanded(open ? null : a.id)} data-testid="show-evidence">
                            {t("hiring.ranking.evidence")} <ChevronDown className={cn("transition-transform", open && "rotate-180")} />
                          </Button>
                        </TableCell>
                      </TableRow>
                      {open && (
                        <TableRow data-testid="applicant-evidence">
                          <TableCell colSpan={4 + columns.length} className="bg-muted/30 whitespace-normal">
                            <ul className="grid gap-3 py-1 sm:grid-cols-2">
                              {a.match.requirements.map((r) => (
                                <li key={r.id} className="flex min-w-0 flex-col gap-1 text-sm">
                                  <p className="break-words">
                                    <span className="font-medium">{r.text}</span>{" "}
                                    <span className="text-muted-foreground">
                                      · {t(`career.match.status.${r.status}`)} · {t("hiring.form.weight")} {criteria.find((c) => c.id === r.id)?.weight ?? r.weight}
                                    </span>
                                  </p>
                                  <p className="text-xs text-muted-foreground">{pick(r.note, locale)}</p>
                                  <EvidenceList items={r.evidence} max={2} />
                                </li>
                              ))}
                            </ul>
                          </TableCell>
                        </TableRow>
                      )}
                    </Fragment>
                  );
                })}
              </TableBody>
            </Table>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
