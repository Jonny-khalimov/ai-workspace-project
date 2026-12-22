"use client";

import { ChevronLeft, ChevronRight, Lock, Search, Trash2, Users } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { DocumentTable, isBusy } from "@/components/documents/document-table";
import { UploadDropzone, type UploadItem } from "@/components/documents/upload-dropzone";
import { PageHeader } from "@/components/shell/page-header";
import { RowsSkeleton } from "@/components/shell/skeletons";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { ErrorState } from "@/components/error-state";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ApiError, errorMessage } from "@/lib/api";
import {
  ALLOWED_TYPES,
  type DocumentItem,
  type DocumentPage,
  type DocumentScope,
  type FileType,
  MAX_UPLOAD_MB,
  type PrecheckError,
  bulkDeleteDocuments,
  deleteDocument,
  embedDocument,
  listDocuments,
  precheck,
  reprocessDocument,
  uploadDocument,
} from "@/lib/documents";
import { type MessageKey, useI18n } from "@/lib/i18n";
import { useWorkspace } from "@/lib/workspace";

const POLL_MS = 2000;
const PAGE_SIZE = 20;
const ANY = "__any__";
const SORTS = ["created_at_desc", "created_at_asc", "title_asc", "title_desc", "file_size_desc", "file_size_asc"] as const;
type Sort = (typeof SORTS)[number];
type StatusFilter = "ready" | "processing" | "failed";

function useDebounced<T>(value: T, ms: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return debounced;
}

export function DocumentsView() {
  const { t } = useI18n();
  const { teams, teamId } = useWorkspace();

  // Feature 2: "Team documents" (shared) or "My documents" (private: only I can see them).
  const [scope, setScope] = useState<DocumentScope>("team");
  // Filters (page goes back to 1 whenever a filter or the team changes).
  const [name, setName] = useState("");
  const q = useDebounced(name, 300);
  const [fileType, setFileType] = useState<FileType | null>(null);
  const [status, setStatus] = useState<StatusFilter | null>(null);
  const [sort, setSort] = useState<Sort>("created_at_desc");
  const [page, setPage] = useState(1);
  const filterKey = `${scope}|${teamId}|${q}|${fileType}|${status}|${sort}`;
  const [pageFor, setPageFor] = useState(filterKey);
  if (pageFor !== filterKey) {
    // Reset during render (React's recommended way to reset state when an input changes).
    setPageFor(filterKey);
    setPage(1);
  }

  const [data, setData] = useState<{ key: string; page: DocumentPage } | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [confirm, setConfirm] = useState<{ kind: "one"; doc: DocumentItem } | { kind: "bulk"; ids: string[] } | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [uploads, setUploads] = useState<UploadItem[]>([]);
  const [uploadTeam, setUploadTeam] = useState(teams[0]?.id ?? "");
  const uploadSeq = useRef(0);
  const requestKey = `${filterKey}|${page}`;

  // Load the current page. A slow answer for older filters is ignored.
  useEffect(() => {
    let stale = false;
    const [field, order] = splitSort(sort);
    listDocuments({ scope, teamId, q, fileType, status, sort: field, order, page, pageSize: PAGE_SIZE })
      .then((result) => {
        if (stale) return;
        setData({ key: requestKey, page: result });
        setLoadError(null);
      })
      .catch((err: unknown) => !stale && setLoadError(errorMessage(err, t("common.unknownError"))));
    return () => {
      stale = true;
    };
    // `reload` forces a refresh after actions and while polling.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [requestKey, reload]);

  const refresh = useCallback(() => setReload((n) => n + 1), []);
  const current = data?.page ?? null;
  const loading = data?.key !== requestKey && !loadError;

  // Poll every 2 s, but only while something on this page is still being processed or embedded.
  const busy = current?.items.some(isBusy) ?? false;
  useEffect(() => {
    if (!busy) return;
    const timer = setInterval(refresh, POLL_MS);
    return () => clearInterval(timer);
  }, [busy, refresh]);

  const targetTeam = teamId ?? (teams.some((team) => team.id === uploadTeam) ? uploadTeam : (teams[0]?.id ?? ""));

  // --- uploads ---------------------------------------------------------------------------

  const precheckText = (e: PrecheckError): string =>
    e.key === "wrongType"
      ? t("docs.upload.wrongType", { ext: e.ext, allowed: ALLOWED_TYPES.join(", ").toUpperCase() })
      : e.key === "tooBig"
        ? t("docs.upload.tooBig", { mb: MAX_UPLOAD_MB })
        : t("docs.upload.empty");

  const updateUpload = (key: number, patch: Partial<UploadItem>) =>
    setUploads((items) => items.map((u) => (u.key === key ? { ...u, ...patch } : u)));

  async function handleFiles(files: File[]) {
    const team = targetTeam;
    const visibility = scope;
    const items: UploadItem[] = files.map((file) => {
      const problem = precheck(file);
      // Every document (also a private one) belongs to one of my teams: without a team, say so
      // instead of sending a request the API must refuse.
      const error = !team ? t("errors.noTeams") : problem && precheckText(problem);
      return { key: ++uploadSeq.current, name: file.name.normalize("NFC"), progress: 0, error, done: false };
    });
    setUploads((prev) => [...items, ...prev].slice(0, 20));
    let ok = 0;
    await Promise.all(
      files.map(async (file, i) => {
        const item = items[i];
        if (item.error) return;
        try {
          await uploadDocument(team, file, (p) => updateUpload(item.key, { progress: p }), visibility);
          updateUpload(item.key, { progress: 100, done: true });
          ok += 1;
        } catch (err) {
          const message =
            err instanceof ApiError && err.status === 409
              ? t("docs.upload.duplicate", { message: err.message })
              : errorMessage(err, t("docs.upload.failed"));
          updateUpload(item.key, { error: message });
        }
      }),
    );
    if (ok > 0) toast.success(t("docs.upload.uploaded", { n: ok }));
    refresh();
  }

  // --- row actions -----------------------------------------------------------------------

  async function handleReprocess(doc: DocumentItem) {
    try {
      await reprocessDocument(doc.id);
      toast.success(t("docs.actions.reprocessed"));
    } catch (err) {
      toast.error(errorMessage(err, t("common.unknownError")));
    } finally {
      refresh();
    }
  }

  async function handleRetryIndexing(doc: DocumentItem) {
    try {
      await embedDocument(doc.id);
      toast.success(t("docs.index.started"));
    } catch (err) {
      toast.error(errorMessage(err, t("common.unknownError")));
    } finally {
      refresh();
    }
  }

  function select(ids: string[], on: boolean) {
    setSelected((prev) => {
      const next = new Set(prev);
      ids.forEach((id) => (on ? next.add(id) : next.delete(id)));
      return next;
    });
  }

  async function confirmDelete() {
    if (!confirm) return;
    setDeleting(true);
    try {
      if (confirm.kind === "one") {
        await deleteDocument(confirm.doc.id);
        select([confirm.doc.id], false);
        toast.success(t("docs.actions.deleted"));
      } else {
        const result = await bulkDeleteDocuments(confirm.ids);
        select(result.deleted, false);
        if (result.deleted.length) toast.success(t("docs.list.bulkDone", { n: result.deleted.length }));
        if (result.failed.length) toast.error(t("docs.list.bulkFailed", { n: result.failed.length }));
      }
      setConfirm(null);
    } catch (err) {
      toast.error(errorMessage(err, t("common.unknownError")));
    } finally {
      setDeleting(false);
      refresh();
    }
  }

  // --- render ----------------------------------------------------------------------------

  const pages = current ? Math.max(1, Math.ceil(current.total / PAGE_SIZE)) : 1;
  const filtered = Boolean(q || fileType || status);
  const selectedIds = [...selected];

  return (
    <div className="mx-auto flex w-full max-w-6xl flex-col gap-6 p-4 sm:p-8">
      <PageHeader title={t("docs.title")} subtitle={t("docs.subtitle")} />

      <div className="flex flex-col gap-2">
        <Tabs value={scope} onValueChange={(v) => setScope(v as DocumentScope)}>
          <TabsList aria-label={t("docs.scope.label")}>
            <TabsTrigger value="team" data-testid="scope-team">
              <Users />
              {t("docs.scope.team")}
            </TabsTrigger>
            <TabsTrigger value="private" data-testid="scope-private">
              <Lock />
              {t("docs.scope.private")}
            </TabsTrigger>
          </TabsList>
        </Tabs>
        {scope === "private" && <p className="text-xs text-muted-foreground">{t("docs.scope.privateHint")}</p>}
      </div>

      <UploadDropzone
        uploads={uploads}
        onFiles={(files) => void handleFiles(files)}
        onClear={() => setUploads([])}
        teams={teams}
        targetTeamId={targetTeam}
        onTargetTeam={setUploadTeam}
        pickTeam={scope === "team" && teamId === null && teams.length > 1}
      />

      <Card>
        <CardHeader>
          <CardTitle>{scope === "private" ? t("docs.scope.private") : t("docs.list.title")}</CardTitle>
          <CardDescription>
            {busy ? t("docs.list.refreshing") : current ? t("docs.list.total", { n: current.total }) : loadError ? null : t("common.loading")}
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative min-w-48 flex-1">
              <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
              <Input
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder={t("docs.list.filterName")}
                aria-label={t("docs.list.filterName")}
                className="h-8 pl-8"
              />
            </div>
            <FilterSelect
              label={t("docs.list.allTypes")}
              value={fileType ?? ANY}
              options={[[ANY, t("docs.list.allTypes")], ...ALLOWED_TYPES.map((type) => [type, type.toUpperCase()] as [string, string])]}
              onChange={(v) => setFileType(v === ANY ? null : (v as FileType))}
            />
            <FilterSelect
              label={t("docs.list.allStatuses")}
              value={status ?? ANY}
              options={[
                [ANY, t("docs.list.allStatuses")],
                ["ready", t("docs.status.ready")],
                ["processing", t("docs.status.processing")],
                ["failed", t("docs.status.failed")],
              ]}
              onChange={(v) => setStatus(v === ANY ? null : (v as StatusFilter))}
            />
            <FilterSelect
              label={t("docs.list.sortBy")}
              value={sort}
              options={SORTS.map((s) => [s, t(`docs.list.sort.${s}` as MessageKey)] as [string, string])}
              onChange={(v) => setSort(v as Sort)}
            />
          </div>

          {selected.size > 0 && (
            <div className="flex items-center gap-3 rounded-lg bg-muted px-3 py-2 text-sm">
              <span>{t("docs.list.selected", { n: selected.size })}</span>
              <Button size="sm" variant="destructive" className="ml-auto" onClick={() => setConfirm({ kind: "bulk", ids: selectedIds })}>
                <Trash2 />
                {t("docs.list.deleteSelected")}
              </Button>
            </div>
          )}

          {loadError ? (
            <ErrorState message={loadError} onRetry={refresh} />
          ) : loading && !current ? (
            <RowsSkeleton rows={5} />
          ) : current && current.items.length === 0 ? (
            <p className="py-6 text-center text-sm text-muted-foreground" data-testid="documents-empty">
              {filtered ? t("docs.list.emptyFiltered") : t("docs.list.empty")}
            </p>
          ) : current ? (
            <div className={loading ? "opacity-60 transition-opacity" : undefined}>
              <DocumentTable
                documents={current.items}
                showTeam={teamId === null && teams.length > 1}
                selected={selected}
                onSelect={select}
                onReprocess={handleReprocess}
                onRetryIndexing={handleRetryIndexing}
                onDelete={(doc) => setConfirm({ kind: "one", doc })}
              />
            </div>
          ) : null}

          {current && current.total > PAGE_SIZE && (
            <div className="flex items-center justify-end gap-2 text-sm">
              <span className="text-muted-foreground">{t("docs.list.page", { page, pages })}</span>
              <Button
                size="icon-sm"
                variant="outline"
                disabled={page <= 1}
                onClick={() => setPage((p) => p - 1)}
                aria-label={t("docs.list.prev")}
              >
                <ChevronLeft />
              </Button>
              <Button
                size="icon-sm"
                variant="outline"
                disabled={page >= pages}
                onClick={() => setPage((p) => p + 1)}
                aria-label={t("docs.list.next")}
              >
                <ChevronRight />
              </Button>
            </div>
          )}
        </CardContent>
      </Card>

      <AlertDialog open={confirm !== null} onOpenChange={(open) => !open && !deleting && setConfirm(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {confirm?.kind === "bulk" ? t("docs.list.bulkTitle", { n: confirm.ids.length }) : t("docs.actions.deleteTitle")}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {confirm?.kind === "bulk"
                ? t("docs.list.bulkBody")
                : t("docs.actions.deleteBody", { title: confirm?.kind === "one" ? confirm.doc.title : "" })}
            </AlertDialogDescription>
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

function splitSort(sort: Sort): ["created_at" | "title" | "file_size", "asc" | "desc"] {
  const order = sort.endsWith("_asc") ? "asc" : "desc";
  return [sort.replace(/_(asc|desc)$/, "") as "created_at" | "title" | "file_size", order];
}

function FilterSelect({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: string;
  options: [string, string][];
  onChange: (value: string) => void;
}) {
  return (
    <Select items={Object.fromEntries(options)} value={value} onValueChange={(v) => v && onChange(v)}>
      <SelectTrigger size="sm" className="min-w-32" aria-label={label}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {options.map(([v, text]) => (
          <SelectItem key={v} value={v}>
            {text}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
