"use client";

import { useEffect, useState } from "react";

export type LoadState<T> = { status: "loading" } | { status: "error"; message: string } | { status: "ok"; data: T };

/**
 * Load something for a document (its text, its chunks) and remember it per document id.
 * For any other document the state is "loading", so stale data is never shown.
 */
export function useDocumentData<T>(
  documentId: string | null,
  load: (token: string, documentId: string) => Promise<T>,
  getToken: () => Promise<string>,
): LoadState<T> {
  const [loaded, setLoaded] = useState<({ documentId: string } & LoadState<T>) | null>(null);

  useEffect(() => {
    if (!documentId) return;
    let cancelled = false;
    getToken()
      .then((token) => load(token, documentId))
      .then((data) => !cancelled && setLoaded({ documentId, status: "ok", data }))
      .catch((err: unknown) => {
        if (!cancelled) {
          setLoaded({ documentId, status: "error", message: err instanceof Error ? err.message : "Failed to load." });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [documentId, load, getToken]);

  return loaded && loaded.documentId === documentId ? loaded : { status: "loading" };
}
