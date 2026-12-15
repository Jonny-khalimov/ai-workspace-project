"use client";

import { FileUp } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { buttonVariants } from "@/components/ui/button";
import { countReadyDocuments } from "@/lib/documents";
import { useI18n } from "@/lib/i18n";
import { listMeetings } from "@/lib/meetings";
import { useWorkspace } from "@/lib/workspace";

/** Things the AI can search. Most teams have documents: meetings are only counted when there are none. */
async function countSources(teamId: string | null): Promise<number> {
  const documents = await countReadyDocuments(teamId);
  return documents || (await listMeetings(teamId)).filter((m) => m.status === "ready").length;
}

/** Number of READY documents (or meetings) in the selected team (null while loading or on error). */
export function useReadyCount(): number | null {
  const { teamId } = useWorkspace();
  const [state, setState] = useState<{ teamId: string | null; count: number | null } | null>(null);
  useEffect(() => {
    let stale = false;
    countSources(teamId)
      .then((count) => !stale && setState({ teamId, count }))
      .catch(() => !stale && setState({ teamId, count: null }));
    return () => {
      stale = true;
    };
  }, [teamId]);
  return state && state.teamId === teamId ? state.count : null;
}

/** Shown on chat and search when the team has no ready documents: upload first. */
export function EmptyDocuments() {
  const { t } = useI18n();
  const { withTeam } = useWorkspace();
  return (
    <div
      className="m-auto flex max-w-sm flex-col items-center gap-3 rounded-xl border border-dashed p-8 text-center"
      data-testid="empty-documents"
    >
      <span className="flex size-12 items-center justify-center rounded-full bg-primary/10 text-primary">
        <FileUp className="size-6" />
      </span>
      <h2 className="font-semibold">{t("empty.title")}</h2>
      <p className="text-sm text-muted-foreground">{t("empty.body")}</p>
      <Link href={withTeam("/workspace/documents")} className={buttonVariants()}>
        <FileUp />
        {t("empty.upload")}
      </Link>
    </div>
  );
}
