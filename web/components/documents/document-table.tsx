"use client";

import { FileSpreadsheet, FileText, Loader2, RefreshCw, RotateCw, Trash2 } from "lucide-react";
import { useState } from "react";

import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { type DocumentItem, type FileType, formatSize } from "@/lib/documents";
import { cn } from "@/lib/utils";

const TYPE_STYLE: Record<FileType, string> = {
  pdf: "text-red-600",
  docx: "text-blue-600",
  xlsx: "text-emerald-600",
  hwp: "text-sky-600",
  hwpx: "text-sky-600",
};

const STAGE_LABEL: Record<string, string> = {
  uploading: "Uploading",
  downloading: "Downloading",
  parsing: "Extracting text",
  saving: "Saving",
  chunking: "Chunking",
  saving_chunks: "Saving chunks",
  indexing_keywords: "Indexing keywords",
};

const dateFormat = new Intl.DateTimeFormat("ko-KR", { dateStyle: "medium", timeStyle: "short" });

type Props = {
  documents: DocumentItem[];
  onView: (doc: DocumentItem) => void;
  onReprocess: (doc: DocumentItem) => Promise<void>;
  onRetryIndexing: (doc: DocumentItem) => Promise<void>;
  onDelete: (doc: DocumentItem) => Promise<void>;
};

export function DocumentTable({ documents, onView, onReprocess, onRetryIndexing, onDelete }: Props) {
  const [confirming, setConfirming] = useState<DocumentItem | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  if (documents.length === 0) {
    return <p className="text-sm text-muted-foreground">No documents in this team yet. Upload one above.</p>;
  }

  async function confirmDelete() {
    if (!confirming) return;
    setDeleting(true);
    setDeleteError(null);
    try {
      await onDelete(confirming);
      setConfirming(null);
    } catch (err) {
      setDeleteError(err instanceof Error ? err.message : "Delete failed.");
    } finally {
      setDeleting(false);
    }
  }

  return (
    <>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Title</TableHead>
            <TableHead>Size</TableHead>
            <TableHead>Chunks</TableHead>
            <TableHead>Uploaded by</TableHead>
            <TableHead>Date</TableHead>
            <TableHead>Status</TableHead>
            <TableHead className="text-right">Actions</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {documents.map((doc) => {
            const Icon = doc.file_type === "xlsx" ? FileSpreadsheet : FileText;
            return (
              <TableRow key={doc.id}>
                <TableCell className="max-w-72">
                  <div className="flex items-center gap-2">
                    <Icon className={cn("size-4 shrink-0", doc.file_type && TYPE_STYLE[doc.file_type])} />
                    <span className="truncate font-medium" title={doc.title}>
                      {doc.title}
                    </span>
                    <span className="text-xs uppercase text-muted-foreground">{doc.file_type}</span>
                  </div>
                </TableCell>
                <TableCell className="text-muted-foreground">{formatSize(doc.file_size)}</TableCell>
                <TableCell className="text-muted-foreground tabular-nums">{doc.chunk_count ?? "-"}</TableCell>
                <TableCell className="text-muted-foreground">{doc.uploaded_by_name ?? "-"}</TableCell>
                <TableCell className="text-muted-foreground">{dateFormat.format(new Date(doc.created_at))}</TableCell>
                <TableCell className="max-w-64">
                  <StatusBadge doc={doc} onRetryIndexing={onRetryIndexing} />
                </TableCell>
                <TableCell>
                  <div className="flex justify-end gap-1">
                    <Button variant="outline" size="sm" disabled={doc.status !== "ready"} onClick={() => onView(doc)}>
                      Open
                    </Button>
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      aria-label="Reprocess"
                      title="Reprocess"
                      disabled={
                        doc.status === "processing" || doc.status === "uploading" || doc.embedding_status === "embedding"
                      }
                      onClick={() => void onReprocess(doc)}
                    >
                      <RefreshCw />
                    </Button>
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      aria-label="Delete"
                      title="Delete"
                      onClick={() => {
                        setDeleteError(null);
                        setConfirming(doc);
                      }}
                    >
                      <Trash2 />
                    </Button>
                  </div>
                </TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>

      <AlertDialog open={confirming !== null} onOpenChange={(open) => !open && !deleting && setConfirming(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete this document?</AlertDialogTitle>
            <AlertDialogDescription>
              “{confirming?.title}” and its extracted text will be permanently deleted for everyone in this team.
            </AlertDialogDescription>
          </AlertDialogHeader>
          {deleteError && <p className="text-sm text-destructive">{deleteError}</p>}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleting}>Cancel</AlertDialogCancel>
            <Button variant="destructive" onClick={() => void confirmDelete()} disabled={deleting}>
              {deleting ? "Deleting…" : "Delete"}
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}

function StatusBadge({
  doc,
  onRetryIndexing,
}: {
  doc: DocumentItem;
  onRetryIndexing: (doc: DocumentItem) => Promise<void>;
}) {
  if (doc.status === "ready") {
    return <IndexBadge doc={doc} onRetryIndexing={onRetryIndexing} />;
  }
  if (doc.status === "failed") {
    return (
      <div className="flex flex-col gap-1">
        <Badge variant="destructive">Failed</Badge>
        {doc.error_message && <span className="text-xs whitespace-normal text-destructive">{doc.error_message}</span>}
      </div>
    );
  }
  const stage = doc.processing_stage ? STAGE_LABEL[doc.processing_stage] : "Queued";
  return (
    <Badge variant="outline" className="gap-1">
      <Loader2 className="size-3 animate-spin" />
      {doc.status === "uploading" ? "Uploading" : stage}
    </Badge>
  );
}

/**
 * A ready document is searchable by keyword right away; the AI (vector) index follows.
 * "Fully indexed" = every chunk has an embedding. Otherwise "Keyword ready" + progress.
 */
function IndexBadge({ doc, onRetryIndexing }: { doc: DocumentItem; onRetryIndexing: (doc: DocumentItem) => Promise<void> }) {
  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState<string | null>(null);
  const total = doc.chunk_count ?? 0;
  const progress = `AI index ${doc.embedded_chunks}/${total}`;

  if (doc.embedding_status === "done") {
    return (
      <Badge variant="secondary" title={progress}>
        Fully indexed
      </Badge>
    );
  }
  if (doc.embedding_status === "embedding") {
    return (
      <div className="flex flex-col items-start gap-1">
        <Badge variant="outline">Keyword ready</Badge>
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
      <Badge variant="outline">Keyword ready</Badge>
      <span className={cn("text-xs tabular-nums", warn ? "text-amber-700 dark:text-amber-400" : "text-muted-foreground")}>
        {progress}
      </span>
      {doc.embedding_error && <span className="text-xs whitespace-normal text-muted-foreground">{doc.embedding_error}</span>}
      {retryError && <span className="text-xs whitespace-normal text-destructive">{retryError}</span>}
      <Button
        variant="link"
        size="sm"
        className="h-auto gap-1 p-0 text-xs"
        disabled={retrying}
        onClick={() => {
          setRetrying(true);
          setRetryError(null);
          onRetryIndexing(doc)
            .catch((err: unknown) => setRetryError(err instanceof Error ? err.message : "Could not start indexing."))
            .finally(() => setRetrying(false));
        }}
      >
        <RotateCw className={cn("size-3", retrying && "animate-spin")} />
        Retry indexing
      </Button>
    </div>
  );
}
