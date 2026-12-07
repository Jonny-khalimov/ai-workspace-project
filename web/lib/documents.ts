/**
 * Typed calls to the FastAPI /documents endpoints.
 * Every call sends the user's Supabase access token; the backend runs the query as that user (RLS).
 */

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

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

export type DocumentItem = {
  id: string;
  team_id: string;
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
};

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
};

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
    public documentId?: string,
  ) {
    super(message);
  }
}

/** FastAPI errors look like {"detail": "..."} or {"detail": {"message": "...", "document_id": "..."}}. */
function toApiError(status: number, body: unknown): ApiError {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") return new ApiError(detail, status);
  if (detail && typeof detail === "object" && "message" in detail) {
    const d = detail as { message: string; document_id?: string };
    return new ApiError(d.message, status, d.document_id);
  }
  return new ApiError(`Request failed (HTTP ${status})`, status);
}

async function request<T>(token: string, path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: { ...init.headers, Authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  if (!res.ok) throw toApiError(res.status, await res.json().catch(() => null));
  return (res.status === 204 ? undefined : await res.json()) as T;
}

export const listDocuments = (token: string, teamId: string) =>
  request<DocumentItem[]>(token, `/documents?team_id=${encodeURIComponent(teamId)}`);

export const getDocumentText = (token: string, id: string) =>
  request<ParsedDocument>(token, `/documents/${id}/text`);

export const getDocumentChunks = (token: string, id: string) =>
  request<ChunkItem[]>(token, `/documents/${id}/chunks`);

export const reprocessDocument = (token: string, id: string) =>
  request<DocumentItem>(token, `/documents/${id}/reprocess`, { method: "POST" });

/** Resume / retry embedding: only chunks without a vector are embedded. */
export const embedDocument = (token: string, id: string) =>
  request<DocumentItem>(token, `/documents/${id}/embed`, { method: "POST" });

export const deleteDocument = (token: string, id: string) =>
  request<void>(token, `/documents/${id}`, { method: "DELETE" });

/** Upload with progress. fetch() can't report upload progress, XMLHttpRequest can. */
export function uploadDocument(
  token: string,
  teamId: string,
  file: File,
  onProgress: (percent: number) => void,
): Promise<DocumentItem> {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    form.append("team_id", teamId);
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
export function precheck(file: File): string | null {
  const ext = file.name.split(".").pop()?.toLowerCase() ?? "";
  if (!(ALLOWED_TYPES as readonly string[]).includes(ext)) {
    return `Wrong type: .${ext || "?"} is not supported (allowed: ${ALLOWED_TYPES.join(", ").toUpperCase()}).`;
  }
  if (file.size > MAX_UPLOAD_MB * 1024 * 1024) return `Too big: the limit is ${MAX_UPLOAD_MB} MB.`;
  if (file.size === 0) return "The file is empty.";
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
