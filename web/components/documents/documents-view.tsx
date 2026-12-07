"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { DocumentTable } from "@/components/documents/document-table";
import { DocumentTextSheet } from "@/components/documents/document-text-sheet";
import { UploadDropzone, type UploadItem } from "@/components/documents/upload-dropzone";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import {
  ApiError,
  type DocumentItem,
  deleteDocument,
  embedDocument,
  listDocuments,
  precheck,
  reprocessDocument,
  uploadDocument,
} from "@/lib/documents";
import { createClient } from "@/lib/supabase/client";

const POLL_MS = 2000;

type Team = { id: string; name: string };

/** The user's current access token (supabase-js refreshes it when needed). */
async function getToken(): Promise<string> {
  const { data } = await createClient().auth.getSession();
  if (!data.session) throw new ApiError("Your session expired. Please log in again.", 401);
  return data.session.access_token;
}

type LoadResult = { ok: true; documents: DocumentItem[] } | { ok: false; error: string };

async function fetchDocuments(teamId: string): Promise<LoadResult> {
  try {
    return { ok: true, documents: await listDocuments(await getToken(), teamId) };
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : "Could not load documents." };
  }
}

export function DocumentsView({ teams }: { teams: Team[] }) {
  const [teamId, setTeamId] = useState(teams[0].id);
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [uploads, setUploads] = useState<UploadItem[]>([]);
  const [viewing, setViewing] = useState<DocumentItem | null>(null);
  const uploadSeq = useRef(0);

  const apply = useCallback((result: LoadResult) => {
    if (result.ok) {
      setDocuments(result.documents);
      setLoadError(null);
    } else {
      setLoadError(result.error);
    }
    setLoaded(true);
  }, []);

  const refresh = useCallback(async () => apply(await fetchDocuments(teamId)), [teamId, apply]);

  // Load when the team changes. A slow answer for a previous team is ignored.
  useEffect(() => {
    let stale = false;
    void fetchDocuments(teamId).then((result) => !stale && apply(result));
    return () => {
      stale = true;
    };
  }, [teamId, apply]);

  // Poll every 2 s, but only while something is still being processed or embedded.
  const busy = documents.some(
    (d) => d.status === "processing" || d.status === "uploading" || d.embedding_status === "embedding",
  );
  useEffect(() => {
    if (!busy) return;
    const timer = setInterval(() => void refresh(), POLL_MS);
    return () => clearInterval(timer);
  }, [busy, refresh]);

  const updateUpload = (key: number, patch: Partial<UploadItem>) =>
    setUploads((items) => items.map((u) => (u.key === key ? { ...u, ...patch } : u)));

  async function handleFiles(files: File[]) {
    const targetTeam = teamId;
    const items = files.map((file) => ({
      key: ++uploadSeq.current,
      name: file.name.normalize("NFC"),
      progress: 0,
      error: precheck(file),
      done: false,
    }));
    setUploads((prev) => [...items, ...prev].slice(0, 20));

    await Promise.all(
      files.map(async (file, i) => {
        const item = items[i];
        if (item.error) return;
        try {
          const token = await getToken();
          await uploadDocument(token, targetTeam, file, (p) => updateUpload(item.key, { progress: p }));
          updateUpload(item.key, { progress: 100, done: true });
        } catch (err) {
          const message =
            err instanceof ApiError && err.status === 409
              ? `Duplicate: ${err.message}`
              : err instanceof Error
                ? err.message
                : "Upload failed.";
          updateUpload(item.key, { error: message });
        }
      }),
    );
    if (targetTeam === teamId) await refresh();
  }

  async function handleReprocess(doc: DocumentItem) {
    try {
      await reprocessDocument(await getToken(), doc.id);
    } finally {
      await refresh();
    }
  }

  async function handleRetryIndexing(doc: DocumentItem) {
    try {
      await embedDocument(await getToken(), doc.id);
    } finally {
      await refresh(); // errors go back to the row, which shows them
    }
  }

  async function handleDelete(doc: DocumentItem) {
    await deleteDocument(await getToken(), doc.id);
    if (viewing?.id === doc.id) setViewing(null);
    await refresh();
  }

  return (
    <div className="flex flex-col gap-6">
      <div className="flex items-center gap-3">
        <span className="text-sm text-muted-foreground">Team</span>
        <Select
          items={Object.fromEntries(teams.map((t) => [t.id, t.name]))}
          value={teamId}
          onValueChange={(value) => {
            if (!value || value === teamId) return;
            setLoaded(false);
            setTeamId(value);
          }}
        >
          <SelectTrigger className="min-w-48" aria-label="Team">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {teams.map((t) => (
              <SelectItem key={t.id} value={t.id}>
                {t.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      <UploadDropzone uploads={uploads} onFiles={handleFiles} onClear={() => setUploads([])} />

      <Card>
        <CardHeader>
          <CardTitle>Files</CardTitle>
          <CardDescription>
            {busy ? "Processing… this list refreshes every 2 seconds." : "Only members of this team can see these files."}
          </CardDescription>
        </CardHeader>
        <CardContent>
          {loadError ? (
            <p className="text-sm text-destructive">{loadError}</p>
          ) : !loaded ? (
            <p className="text-sm text-muted-foreground">Loading…</p>
          ) : (
            <DocumentTable
              documents={documents}
              onView={setViewing}
              onReprocess={handleReprocess}
              onRetryIndexing={handleRetryIndexing}
              onDelete={handleDelete}
            />
          )}
        </CardContent>
      </Card>

      <DocumentTextSheet document={viewing} getToken={getToken} onClose={() => setViewing(null)} />
    </div>
  );
}
