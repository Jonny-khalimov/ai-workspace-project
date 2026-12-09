"use client";

import { FileSpreadsheet, FileText, Loader2, RefreshCw, RotateCw, Trash2, TriangleAlert } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { type DocumentItem, type FileType, formatSize } from "@/lib/documents";
import { formatDateTime, useI18n } from "@/lib/i18n";
import { cn } from "@/lib/utils";
import { useWorkspace } from "@/lib/workspace";

export const TYPE_STYLE: Record<FileType, string> = {
  pdf: "text-red-600",
  docx: "text-blue-600",
  xlsx: "text-emerald-600",
  hwp: "text-sky-600",
  hwpx: "text-sky-600",
};

export function FileIcon({ type, className }: { type: FileType | null; className?: string }) {
  const Icon = type === "xlsx" ? FileSpreadsheet : FileText;
  return <Icon className={cn("size-4 shrink-0", type && TYPE_STYLE[type], className)} />;
}

export const isBusy = (d: DocumentItem) =>
  d.status === "processing" ||
  d.status === "uploading" ||
  d.embedding_status === "embedding" ||
  d.injection_scan_status === "scanning";

/** Step 11: ⚠️ when the injection scanner flagged text in this document that tries to instruct the AI. */
export function InjectionBadge({ doc }: { doc: DocumentItem }) {
  const { t } = useI18n();
  if (!doc.injection_flagged_chunks) return null;
  return (
    <Badge
      variant="outline"
      className="gap-1 border-amber-500/50 bg-amber-500/10 text-amber-700 dark:text-amber-400"
      title={t("docs.injection.flaggedHint")}
    >
      <TriangleAlert className="size-3" />
      {t("docs.injection.flagged", { n: doc.injection_flagged_chunks })}
    </Badge>
  );
}

type Props = {
  documents: DocumentItem[];
  showTeam: boolean;
  selected: Set<string>;
  onSelect: (ids: string[], on: boolean) => void;
  onReprocess: (doc: DocumentItem) => Promise<void>;
  onRetryIndexing: (doc: DocumentItem) => Promise<void>;
  onDelete: (doc: DocumentItem) => void;
};

export function DocumentTable({ documents, showTeam, selected, onSelect, onReprocess, onRetryIndexing, onDelete }: Props) {
  const { t, locale } = useI18n();
  const { teams, withTeam } = useWorkspace();
  const teamName = new Map(teams.map((team) => [team.id, team.name]));
  const pageIds = documents.map((d) => d.id);
  const allOn = pageIds.length > 0 && pageIds.every((id) => selected.has(id));
  const someOn = pageIds.some((id) => selected.has(id));

  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead className="w-8">
            <Checkbox
              checked={allOn}
              indeterminate={someOn && !allOn}
              onCheckedChange={(on) => onSelect(pageIds, on)}
              aria-label={t("docs.list.selectAll")}
            />
          </TableHead>
          <TableHead>{t("docs.col.title")}</TableHead>
          {showTeam && <TableHead className="hidden md:table-cell">{t("docs.col.team")}</TableHead>}
          <TableHead className="hidden sm:table-cell">{t("docs.col.size")}</TableHead>
          <TableHead className="hidden lg:table-cell">{t("docs.col.uploader")}</TableHead>
          <TableHead className="hidden md:table-cell">{t("docs.col.date")}</TableHead>
          <TableHead>{t("docs.col.status")}</TableHead>
          <TableHead className="text-right">
            <span className="sr-only">{t("docs.col.actions")}</span>
          </TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {documents.map((doc) => (
          <TableRow
            key={doc.id}
            data-state={selected.has(doc.id) ? "selected" : undefined}
            data-testid="document-row"
            data-status={doc.status}
            data-embedding={doc.embedding_status}
          >
            <TableCell>
              <Checkbox
                checked={selected.has(doc.id)}
                onCheckedChange={(on) => onSelect([doc.id], on)}
                aria-label={t("docs.list.selectRow", { title: doc.title })}
              />
            </TableCell>
            <TableCell className="max-w-72">
              <Link href={withTeam(`/workspace/documents/${doc.id}`)} className="flex items-center gap-2 hover:underline">
                <FileIcon type={doc.file_type} />
                <span className="truncate font-medium" title={doc.title}>
                  {doc.title}
                </span>
                <span className="text-xs uppercase text-muted-foreground">{doc.file_type}</span>
                <InjectionBadge doc={doc} />
              </Link>
            </TableCell>
            {showTeam && (
              <TableCell className="hidden text-muted-foreground md:table-cell">{teamName.get(doc.team_id) ?? "-"}</TableCell>
            )}
            <TableCell className="hidden text-muted-foreground sm:table-cell">{formatSize(doc.file_size)}</TableCell>
            <TableCell className="hidden text-muted-foreground lg:table-cell">{doc.uploaded_by_name ?? "-"}</TableCell>
            <TableCell className="hidden text-muted-foreground md:table-cell">{formatDateTime(doc.created_at, locale)}</TableCell>
            <TableCell className="max-w-64">
              <StatusBadge doc={doc} onRetryIndexing={onRetryIndexing} />
            </TableCell>
            <TableCell>
              <div className="flex justify-end gap-1">
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label={t("docs.actions.reprocess")}
                  title={t("docs.actions.reprocess")}
                  disabled={isBusy(doc)}
                  onClick={() => void onReprocess(doc)}
                >
                  <RefreshCw />
                </Button>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label={t("docs.actions.delete")}
                  title={t("docs.actions.delete")}
                  onClick={() => onDelete(doc)}
                >
                  <Trash2 />
                </Button>
              </div>
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

export function StatusBadge({
  doc,
  onRetryIndexing,
}: {
  doc: DocumentItem;
  onRetryIndexing: (doc: DocumentItem) => Promise<void>;
}) {
  const { t } = useI18n();
  if (doc.status === "ready") return <IndexBadge doc={doc} onRetryIndexing={onRetryIndexing} />;
  if (doc.status === "failed") {
    return (
      <div className="flex flex-col gap-1">
        <Badge variant="destructive">{t("docs.status.failed")}</Badge>
        {doc.error_message && <span className="text-xs whitespace-normal text-destructive">{doc.error_message}</span>}
      </div>
    );
  }
  const label =
    doc.status === "uploading"
      ? t("docs.status.uploading")
      : doc.processing_stage
        ? t(`docs.stage.${doc.processing_stage}`)
        : t("docs.status.queued");
  return (
    <Badge variant="outline" className="gap-1">
      <Loader2 className="size-3 animate-spin" />
      {label}
    </Badge>
  );
}

/**
 * A ready document is searchable by keyword right away; the AI (vector) index follows.
 * "Fully indexed" = every chunk has an embedding. Otherwise "Keyword ready" + progress.
 */
function IndexBadge({ doc, onRetryIndexing }: { doc: DocumentItem; onRetryIndexing: (doc: DocumentItem) => Promise<void> }) {
  const { t } = useI18n();
  const [retrying, setRetrying] = useState(false);
  const progress = t("docs.index.progress", { done: doc.embedded_chunks, total: doc.chunk_count ?? 0 });

  if (doc.embedding_status === "done") {
    return (
      <Badge variant="secondary" title={progress}>
        {t("docs.index.full")}
      </Badge>
    );
  }
  if (doc.embedding_status === "embedding") {
    return (
      <div className="flex flex-col items-start gap-1">
        <Badge variant="outline">{t("docs.index.keyword")}</Badge>
        <span className="flex items-center gap-1 text-xs text-muted-foreground tabular-nums">
          <Loader2 className="size-3 animate-spin" />
          {progress}
        </span>
      </div>
    );
  }
  // pending (not started), partial (quota ran out halfway) or failed (nothing embedded)
  const warn = doc.embedding_status === "partial" || doc.embedding_status === "failed";
  return (
    <div className="flex flex-col items-start gap-1">
      <Badge variant="outline">{t("docs.index.keyword")}</Badge>
      <span className={cn("text-xs tabular-nums", warn ? "text-amber-700 dark:text-amber-400" : "text-muted-foreground")}>
        {progress}
      </span>
      {doc.embedding_error && <span className="text-xs whitespace-normal text-muted-foreground">{doc.embedding_error}</span>}
      <Button
        variant="link"
        size="sm"
        className="h-auto gap-1 p-0 text-xs"
        disabled={retrying}
        onClick={() => {
          setRetrying(true);
          onRetryIndexing(doc).finally(() => setRetrying(false));
        }}
      >
        <RotateCw className={cn("size-3", retrying && "animate-spin")} />
        {t("docs.index.retry")}
      </Button>
    </div>
  );
}
