/**
 * Typed calls to the FastAPI /documents endpoints.
 * Every call sends the user's Supabase access token; the backend runs the query as that user (RLS).
 */

import { API_URL, ApiError, api, getToken, query, toApiError } from "@/lib/api";

export const ALLOWED_TYPES = ["pdf", "docx", "xlsx", "hwp", "hwpx"] as const;
export type FileType = (typeof ALLOWED_TYPES)[number];
export const MAX_UPLOAD_MB = 20;

export type DocumentStatus = "uploading" | "processing" | "ready" | "failed";
export type ProcessingStage =
  | "uploading"
  | "downloading"
  | "parsing"
  | "saving"
  | "chunking"
  | "saving_chunks"
  | "indexing_keywords";
/** Runs after the document is ready (keyword search already works). */
export type EmbeddingStatus = "pending" | "embedding" | "done" | "partial" | "failed";
/** Step 11: prompt-injection scan of the chunks. "pending" = not scanned yet (guard unavailable). */
export type InjectionScanStatus = "pending" | "scanning" | "done";

export type DocumentItem = {
  id: string;
  team_id: string;
  mime_type: string | null;
  updated_at: string;
  title: string;
  file_type: FileType | null;
  file_size: number | null;
  status: DocumentStatus;
  processing_stage: ProcessingStage | null;
  error_message: string | null;
  page_count: number | null;
  chunk_count: number | null;
  embedding_status: EmbeddingStatus;
  embedded_chunks: number; // chunks with a vector: "AI index 12/19"
  embedding_error: string | null;
  uploaded_by_name: string | null;
  created_at: string;
  injection_scan_status: InjectionScanStatus;
  injection_flagged_chunks: number; // chunks that try to instruct the AI
  owner_id: string | null; // Feature 2: set = a private "My documents" file (only the owner sees it)
  private: boolean;
};

/** Feature 2: team documents (shared) or my private ones ("My documents"). */
export type DocumentScope = "team" | "private";

export type Block = {
  type: "heading" | "paragraph" | "table" | "list";
  text: string;
  page_number: number | null;
  section_title: string | null;
  order: number;
  metadata: Record<string, unknown>;
};

export type ParsedDocument = {
  title: string;
  file_type: FileType;
  page_count: number | null;
  blocks: Block[];
  warnings: string[];
};

export type ChunkItem = {
  id: string;
  chunk_index: number;
  chunk_type: "text" | "table";
  content: string;
  heading_path: string[];
  page_start: number | null;
  page_end: number | null;
  char_count: number | null;
  token_estimate: number | null;
  block_orders: number[];
  overlap_chars: number; // leading characters repeated from the previous chunk
  context: string | null; // tables: caption / sentence before the table (not part of content)
  search_terms: string | null; // Kiwi terms in the keyword index (content_morphs)
  injection_score: number | null; // 0-1 from Prompt Guard; null = not scanned
  injection_flagged: boolean;
  injection_scan: "pending" | "done" | null;
};

export type DocumentPage = { items: DocumentItem[]; total: number; page: number; page_size: number };
export type SortKey = "created_at" | "title" | "file_size";
export type ListParams = {
  scope?: DocumentScope;
  teamId?: string | null; // null/undefined = all of my teams
  q?: string;
  fileType?: FileType | null;
  status?: "ready" | "processing" | "failed" | null;
  sort?: SortKey;
  order?: "asc" | "desc";
  page?: number;
  pageSize?: number;
};

export { ApiError };

export const listDocuments = (p: ListParams = {}) =>
  api<DocumentPage>(
    `/documents${query({
      scope: p.scope === "private" ? "private" : undefined,
      team_id: p.teamId,
      q: p.q?.trim(),
      file_type: p.fileType,
      status: p.status,
      sort: p.sort,
      order: p.order,
      page: p.page,
      page_size: p.pageSize,
    })}`,
  );

/** How many READY documents a team (or all my teams) has: drives the "upload first" empty state. */
export const countReadyDocuments = async (teamId: string | null) =>
  (await listDocuments({ teamId, status: "ready", pageSize: 1 })).total;

export const getDocument = (id: string) => api<DocumentItem>(`/documents/${id}`);

export const getDocumentText = (id: string) => api<ParsedDocument>(`/documents/${id}/text`);

export const getDocumentChunks = (id: string) => api<ChunkItem[]>(`/documents/${id}/chunks`);

export const reprocessDocument = (id: string) => api<DocumentItem>(`/documents/${id}/reprocess`, { method: "POST" });

/** Resume / retry embedding: only chunks without a vector are embedded. */
export const embedDocument = (id: string) => api<DocumentItem>(`/documents/${id}/embed`, { method: "POST" });

/** Re-run the injection scan for chunks that are still "pending". */
export const scanDocument = (id: string) => api<DocumentItem>(`/documents/${id}/scan`, { method: "POST" });

export const deleteDocument = (id: string) => api<void>(`/documents/${id}`, { method: "DELETE" });

export const bulkDeleteDocuments = (ids: string[]) =>
  api<{ deleted: string[]; failed: string[] }>("/documents/bulk-delete", { method: "POST", json: { document_ids: ids } });

/** Short-lived signed URL for the original file (expires in minutes). */
export const getFileUrl = (id: string, download = false) =>
  api<{ url: string; expires_in: number }>(`/documents/${id}/file-url${query({ download: download || undefined })}`);

/** Questions for an empty chat, made from heading titles (no LLM call). */
export const getSuggestions = (teamId: string | null, language: "ko" | "en" = "ko") =>
  api<{ questions: string[] }>(
    `/documents/suggestions${query({ team_id: teamId, language: language === "en" ? "en" : undefined })}`,
  );

/** Upload with progress. fetch() can't report upload progress, XMLHttpRequest can. */
export async function uploadDocument(
  teamId: string,
  file: File,
  onProgress: (percent: number) => void,
  scope: DocumentScope = "team",
): Promise<DocumentItem> {
  const token = await getToken();
  return new Promise((resolve, reject) => {
    const form = new FormData();
    form.append("team_id", teamId);
    form.append("visibility", scope);
    form.append("file", file, file.name);

    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_URL}/documents`);
    xhr.setRequestHeader("Authorization", `Bearer ${token}`);
    xhr.responseType = "json";
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress(Math.round((e.loaded / e.total) * 100));
    };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) resolve(xhr.response as DocumentItem);
      else reject(toApiError(xhr.status, xhr.response));
    };
    xhr.onerror = () => reject(new ApiError("Network error: is the API running?", 0));
    xhr.send(form);
  });
}

/** Checks we can do before uploading (the server checks again, including the real file type). */
export type PrecheckError = { key: "wrongType"; ext: string } | { key: "tooBig" } | { key: "empty" };

export function precheck(file: File): PrecheckError | null {
  const ext = file.name.split(".").pop()?.toLowerCase() ?? "";
  if (!(ALLOWED_TYPES as readonly string[]).includes(ext)) return { key: "wrongType", ext: ext || "?" };
  if (file.size > MAX_UPLOAD_MB * 1024 * 1024) return { key: "tooBig" };
  if (file.size === 0) return { key: "empty" };
  return null;
}

/** Parse a Markdown table produced by the backend into rows of cells. */
export function parseMarkdownTable(markdown: string): string[][] {
  return markdown
    .split("\n")
    .filter((line) => line.trim().startsWith("|") && !/^\|[\s:|-]*-{3}[\s:|-]*$/.test(line.trim()))
    .map((line) =>
      line
        .trim()
        .replace(/^\||\|$/g, "")
        .split(/(?<!\\)\|/)
        .map((cell) => cell.trim().replace(/\\\|/g, "|")),
    );
}

export function formatSize(bytes: number | null): string {
  if (bytes == null) return "-";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
