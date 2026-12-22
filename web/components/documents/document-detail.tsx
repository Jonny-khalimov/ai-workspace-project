"use client";

import { ArrowLeft, Download, Languages, Lock, MessageSquare, RefreshCw, RotateCw, Trash2, TriangleAlert } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";

import { ChunkList } from "@/components/documents/chunk-list";
import { FileIcon, InjectionBadge, StatusBadge, isBusy } from "@/components/documents/document-table";
import { MarkdownTable } from "@/components/documents/markdown-table";
import { TranslationView } from "@/components/documents/translation-view";
import { PageSkeleton } from "@/components/shell/skeletons";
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
import { ErrorState } from "@/components/error-state";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ApiError, errorMessage } from "@/lib/api";
import {
  type Block,
  type ChunkItem,
  type DocumentItem,
  type ParsedDocument,
  deleteDocument,
  embedDocument,
  formatSize,
  getDocument,
  getDocumentChunks,
  getDocumentText,
  getFileUrl,
  reprocessDocument,
  scanDocument,
} from "@/lib/documents";
import { formatDateTime, useI18n } from "@/lib/i18n";
import { useWorkspace } from "@/lib/workspace";

const POLL_MS = 2000;
type Tab = "preview" | "text" | "chunks" | "translation";
type Load<T> = { status: "loading" } | { status: "ok"; data: T } | { status: "error"; message: string; retry: () => void };

/** Load something for the document once it is ready; reloads when `version` changes (after reprocessing). */
function useReadyData<T>(id: string, ready: boolean, version: string, fetcher: (id: string) => Promise<T>): Load<T> {
  const { t } = useI18n();
  const [state, setState] = useState<{ key: string; load: Load<T> } | null>(null);
  const [attempt, setAttempt] = useState(0);
  const key = `${id}|${version}|${attempt}`;
  useEffect(() => {
    if (!ready) return;
    let stale = false;
    const retry = () => setAttempt((n) => n + 1);
    fetcher(id)
      .then((data) => !stale && setState({ key, load: { status: "ok", data } }))
      .catch((err: unknown) => !stale && setState({ key, load: { status: "error", message: errorMessage(err, t("common.unknownError")), retry } }));
    return () => {
      stale = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, ready, key, fetcher]);
  return state?.key === key ? state.load : { status: "loading" };
}

/**
 * /workspace/documents/[id]
 * ?page=N  (from a citation) → PDF: Preview tab at that page.
 * ?chunk=ID (from a citation) → other formats: Chunks tab, scrolled to that chunk.
 */
export function DocumentDetail() {
  const { t, locale } = useI18n();
  const { withTeam } = useWorkspace();
  const router = useRouter();
  const { id } = useParams<{ id: string }>();
  const params = useSearchParams();
  const page = Number(params.get("page")) || null;
  const focusChunk = params.get("chunk");

  const [doc, setDoc] = useState<DocumentItem | null>(null);
  const [loadError, setLoadError] = useState<{ message: string; notFound: boolean } | null>(null);
  const [reload, setReload] = useState(0);
  const [confirming, setConfirming] = useState(false);
  const [deleting, setDeleting] = useState(false);

  useEffect(() => {
    let stale = false;
    getDocument(id)
      .then((d) => {
        if (stale) return;
        setDoc(d);
        setLoadError(null);
      })
      .catch((err: unknown) => {
        if (stale) return;
        const notFound = err instanceof ApiError && err.status === 404;
        setLoadError({ message: errorMessage(err, t("common.unknownError")), notFound });
      });
    return () => {
      stale = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, reload]);

  const refresh = useCallback(() => setReload((n) => n + 1), []);
  const busy = doc ? isBusy(doc) : false;
  useEffect(() => {
    if (!busy) return;
    const timer = setInterval(refresh, POLL_MS);
    return () => clearInterval(timer);
  }, [busy, refresh]);

  const ready = doc?.status === "ready";
  const version = doc ? `${doc.updated_at}` : "";
  const text = useReadyData<ParsedDocument>(id, ready, version, getDocumentText);
  const chunks = useReadyData<ChunkItem[]>(id, ready, version, getDocumentChunks);

  const isPdf = doc?.file_type === "pdf";
  const wanted: Tab = isPdf ? "preview" : focusChunk ? "chunks" : "text";
  // The tab follows the link (a new citation click) until the user picks a tab themselves.
  const linkKey = `${id}|${page}|${focusChunk}`;
  const [picked, setPicked] = useState<{ key: string; tab: Tab } | null>(null);
  const tab = picked?.key === linkKey ? picked.tab : wanted;

  async function run(action: () => Promise<unknown>, done: string) {
    try {
      await action();
      toast.success(done);
    } catch (err) {
      toast.error(errorMessage(err, t("common.unknownError")));
    } finally {
      refresh();
    }
  }

  async function download() {
    try {
      const { url } = await getFileUrl(id, true);
      window.location.assign(url); // the signed URL sends Content-Disposition: attachment
    } catch (err) {
      toast.error(errorMessage(err, t("common.unknownError")));
    }
  }

  async function confirmDelete() {
    setDeleting(true);
    try {
      await deleteDocument(id);
      toast.success(t("docs.actions.deleted"));
      router.push(withTeam("/workspace/documents"));
    } catch (err) {
      toast.error(errorMessage(err, t("common.unknownError")));
      setDeleting(false);
    }
  }

  const back = (
    <Link
      href={withTeam("/workspace/documents")}
      className="flex w-fit items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
    >
      <ArrowLeft className="size-4" />
      {t("doc.back")}
    </Link>
  );

  if (loadError) {
    return (
      <div className="mx-auto flex w-full max-w-6xl flex-col gap-4 p-4 sm:p-8">
        {back}
        {loadError.notFound ? (
          <p className="text-sm text-muted-foreground">{t("doc.notFound")}</p>
        ) : (
          <ErrorState message={loadError.message} onRetry={refresh} />
        )}
      </div>
    );
  }
  if (!doc) return <PageSkeleton />;

  const meta: [string, React.ReactNode][] = [
    [t("doc.meta.type"), (doc.file_type ?? "-").toUpperCase()],
    [t("doc.meta.size"), formatSize(doc.file_size)],
    [t("doc.meta.uploader"), doc.uploaded_by_name ?? "-"],
    [t("doc.meta.date"), formatDateTime(doc.created_at, locale)],
    [t("doc.meta.pages"), doc.page_count ?? "-"],
    [t("doc.meta.chunks"), doc.chunk_count ?? "-"],
    [t("doc.meta.aiIndex"), t("docs.index.progress", { done: doc.embedded_chunks, total: doc.chunk_count ?? 0 })],
    [
      t("doc.meta.security"),
      doc.injection_scan_status !== "done"
        ? t(`docs.injection.${doc.injection_scan_status}`)
        : doc.injection_flagged_chunks
          ? t("docs.injection.flagged", { n: doc.injection_flagged_chunks })
          : t("docs.injection.clean"),
    ],
  ];

  return (
    <div className="mx-auto flex w-full max-w-6xl flex-col gap-5 p-4 sm:p-8">
      {back}

      <header className="flex flex-col gap-3">
        <div className="flex flex-wrap items-start gap-3">
          <FileIcon type={doc.file_type} className="mt-1.5 size-6" />
          <h1 className="min-w-0 flex-1 text-2xl font-semibold break-words">{doc.title}</h1>
          {doc.private && (
            <Badge variant="secondary" title={t("docs.scope.privateHint")} data-testid="private-badge">
              <Lock />
              {t("docs.scope.privateBadge")}
            </Badge>
          )}
          <InjectionBadge doc={doc} />
          <StatusBadge doc={doc} onRetryIndexing={(d) => run(() => embedDocument(d.id), t("docs.index.started"))} />
        </div>
        {doc.injection_flagged_chunks > 0 && (
          <p className="flex items-start gap-1.5 rounded-md bg-warning-subtle p-2 text-sm text-warning-foreground" role="status">
            <TriangleAlert className="mt-0.5 size-4 shrink-0" />
            {t("docs.injection.flaggedHint")}
          </p>
        )}
        <dl className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm sm:grid-cols-4">
          {meta.map(([label, value]) => (
            <div key={label} className="flex gap-2">
              <dt className="text-muted-foreground">{label}</dt>
              <dd className="tabular-nums">{value}</dd>
            </div>
          ))}
        </dl>
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            disabled={!ready}
            render={ready ? <Link href={withTeam(`/workspace/chat?doc=${doc.id}`)} /> : undefined}
            nativeButton={!ready}
          >
            <MessageSquare />
            {t("docs.actions.ask")}
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={!ready}
            onClick={() => setPicked({ key: linkKey, tab: "translation" })}
            data-testid="translate-button"
          >
            <Languages />
            {t("translation.button")}
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() => void run(() => reprocessDocument(doc.id), t("docs.actions.reprocessed"))}
          >
            <RefreshCw />
            {t("docs.actions.reprocess")}
          </Button>
          {ready && doc.embedding_status !== "done" && doc.embedding_status !== "embedding" && (
            <Button size="sm" variant="outline" onClick={() => void run(() => embedDocument(doc.id), t("docs.index.started"))}>
              <RotateCw />
              {t("docs.index.retry")}
            </Button>
          )}
          {ready && doc.injection_scan_status === "pending" && (
            <Button size="sm" variant="outline" onClick={() => void run(() => scanDocument(doc.id), t("docs.injection.rescanStarted"))}>
              <RotateCw />
              {t("docs.injection.rescan")}
            </Button>
          )}
          <Button size="sm" variant="outline" onClick={() => void download()}>
            <Download />
            {t("docs.actions.download")}
          </Button>
          <Button size="sm" variant="outline" className="text-destructive" onClick={() => setConfirming(true)}>
            <Trash2 />
            {t("docs.actions.delete")}
          </Button>
        </div>
      </header>

      {!ready ? (
        <p className="rounded-lg border p-6 text-center text-sm text-muted-foreground">
          {doc.status === "failed" ? doc.error_message : t("doc.notReady")}
        </p>
      ) : (
        <Tabs value={tab} onValueChange={(value) => setPicked({ key: linkKey, tab: value as Tab })}>
          <TabsList className="max-w-full overflow-x-auto">
            <TabsTrigger value="preview">{t("doc.tabs.preview")}</TabsTrigger>
            <TabsTrigger value="text">{t("doc.tabs.text")}</TabsTrigger>
            <TabsTrigger value="chunks">
              {t("doc.tabs.chunks")}
              {chunks.status === "ok" ? ` (${chunks.data.length})` : ""}
            </TabsTrigger>
            <TabsTrigger value="translation" data-testid="translation-tab">
              {t("translation.tab")}
            </TabsTrigger>
          </TabsList>

          <TabsContent value="preview" className="pt-2">
            {isPdf ? (
              <PdfPreview id={doc.id} title={doc.title} page={page} />
            ) : (
              <div className="flex flex-col gap-3">
                <p className="text-sm text-muted-foreground">{t("doc.previewOnlyPdf")}</p>
                <TextView load={text} />
              </div>
            )}
          </TabsContent>
          <TabsContent value="text" className="pt-2">
            <TextView load={text} />
          </TabsContent>
          <TabsContent value="chunks" className="pt-2">
            {chunks.status === "loading" && <p className="text-sm text-muted-foreground">{t("common.loading")}</p>}
            {chunks.status === "error" && <ErrorState compact message={chunks.message} onRetry={chunks.retry} />}
            {chunks.status === "ok" && <ChunkList chunks={chunks.data} focusChunkId={tab === "chunks" ? focusChunk : null} />}
          </TabsContent>
          <TabsContent value="translation" className="pt-2">
            {text.status === "loading" && <p className="text-sm text-muted-foreground">{t("common.loading")}</p>}
            {text.status === "error" && <ErrorState compact message={text.message} onRetry={text.retry} />}
            {text.status === "ok" && tab === "translation" && (
              <TranslationView documentId={doc.id} title={doc.title} version={version} parsed={text.data} />
            )}
          </TabsContent>
        </Tabs>
      )}

      <AlertDialog open={confirming} onOpenChange={(open) => !open && !deleting && setConfirming(false)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("docs.actions.deleteTitle")}</AlertDialogTitle>
            <AlertDialogDescription>{t("docs.actions.deleteBody", { title: doc.title })}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleting}>{t("common.cancel")}</AlertDialogCancel>
            <Button variant="destructive" onClick={() => void confirmDelete()} disabled={deleting}>
              {deleting ? t("docs.actions.deleting") : t("common.delete")}
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}

/**
 * The original PDF in the browser's own viewer. The URL is a signed Storage link created
 * by the API *as this user* (so Storage RLS checks the team) and it expires after a few
 * minutes. The loaded PDF keeps working; a new page jump after expiry asks for a new link.
 */
function PdfPreview({ id, title, page }: { id: string; title: string; page: number | null }) {
  const { t } = useI18n();
  const [link, setLink] = useState<{ url: string; expiresAt: number } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expired, setExpired] = useState(false);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    let stale = false;
    getFileUrl(id)
      .then(({ url, expires_in }) => {
        if (stale) return;
        setLink({ url, expiresAt: Date.now() + expires_in * 1000 });
        setExpired(false);
        setError(null);
      })
      .catch((err: unknown) => !stale && setError(errorMessage(err, t("common.unknownError"))));
    return () => {
      stale = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, nonce]);

  useEffect(() => {
    if (!link) return;
    const timer = setTimeout(() => setExpired(true), Math.max(0, link.expiresAt - Date.now()));
    return () => clearTimeout(timer);
  }, [link]);

  if (error) return <ErrorState compact message={error} onRetry={() => setNonce((n) => n + 1)} />;
  if (!link) return <div className="h-[75vh] animate-pulse rounded-lg bg-muted" />;

  return (
    <div className="flex flex-col gap-2">
      {expired && (
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <span>{t("doc.previewExpired")}</span>
          <Button size="sm" variant="outline" onClick={() => setNonce((n) => n + 1)}>
            {t("doc.previewReload")}
          </Button>
        </div>
      )}
      {/* key: a different #page needs a fresh load, the hash alone does not move an embedded viewer */}
      <iframe
        key={`${link.url}|${page}`}
        src={page ? `${link.url}#page=${page}` : link.url}
        title={t("doc.previewTitle", { title })}
        className="h-[75vh] w-full rounded-lg border"
      />
    </div>
  );
}

function TextView({ load }: { load: Load<ParsedDocument> }) {
  const { t } = useI18n();
  if (load.status === "loading") return <p className="text-sm text-muted-foreground">{t("common.loading")}</p>;
  if (load.status === "error") return <ErrorState compact message={load.message} onRetry={load.retry} />;
  return (
    <div className="flex flex-col gap-3">
      <p className="text-xs text-muted-foreground">{t("doc.blocks", { n: load.data.blocks.length })}</p>
      {load.data.warnings.map((w) => (
        <p key={w} className="flex gap-2 rounded-lg bg-warning-subtle p-3 text-sm text-warning-foreground">
          <TriangleAlert className="size-4 shrink-0" />
          {w}
        </p>
      ))}
      {load.data.blocks.map((block) => (
        <BlockView key={block.order} block={block} />
      ))}
    </div>
  );
}

function BlockView({ block }: { block: Block }) {
  return (
    <div className="group flex gap-3">
      <div className="w-12 shrink-0 pt-0.5 text-right">
        {block.page_number != null && (
          <Badge variant="outline" className="text-2xs">
            p.{block.page_number}
          </Badge>
        )}
      </div>
      <div className="min-w-0 flex-1">
        {block.type === "heading" && <h3 className="text-base font-semibold">{block.text}</h3>}
        {block.type === "paragraph" && <p className="text-sm leading-relaxed whitespace-pre-wrap">{block.text}</p>}
        {block.type === "list" && <p className="border-l-2 pl-3 text-sm leading-relaxed">{block.text}</p>}
        {block.type === "table" && <MarkdownTable markdown={block.text} />}
        {block.type !== "heading" && block.section_title && (
          <p className="mt-0.5 hidden text-xs text-muted-foreground group-hover:block">§ {block.section_title}</p>
        )}
      </div>
    </div>
  );
}
