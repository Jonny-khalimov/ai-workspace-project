/**
 * Feature 2: document translation (Korean -> English) and citation snippet translation.
 *
 * A translation belongs to ONE document version: when the document is reprocessed, the old
 * translation no longer applies and the page offers to translate again.
 */

import { API_URL, api, apiFetch, getToken, toApiError } from "@/lib/api";

export type TargetLanguage = "en";
export type TranslationStatus = "pending" | "running" | "done" | "partial" | "failed";
export type BlockStatus = "done" | "flagged" | "failed";

export type TranslatedBlock = {
  order: number; // same as the Korean block's order
  type: "heading" | "paragraph" | "table" | "list";
  text: string; // tables: a Markdown table with the same rows and columns
  status: BlockStatus;
  missing_numbers: string[]; // flagged: numbers from the Korean text not found in the English
  glossary_missing: string[];
  attempts: number;
};

export type Translation = {
  document_id: string;
  document_version: string;
  target_language: TargetLanguage;
  status: TranslationStatus;
  total_blocks: number;
  done_blocks: number;
  flagged_blocks: number;
  estimated_calls: number;
  llm_calls: number;
  cost_usd: number;
  model: string | null;
  error: string | null;
  blocks: TranslatedBlock[];
  disclaimer: string;
  updated_at: string;
};

export type TranslationEstimate = {
  blocks: number;
  estimated_calls: number;
  max_calls: number;
  too_large: boolean;
  cached: boolean;
  status: TranslationStatus | null;
  daily_limit: number;
  used_today: number;
};

const base = (documentId: string, language: TargetLanguage) => `/documents/${documentId}/translations/${language}`;

export const getTranslationEstimate = (documentId: string, language: TargetLanguage = "en") =>
  api<TranslationEstimate>(`${base(documentId, language)}/estimate`);

/** The translation of the CURRENT version, or null when there is none yet. */
export async function getTranslation(documentId: string, language: TargetLanguage = "en"): Promise<Translation | null> {
  try {
    return await api<Translation>(base(documentId, language));
  } catch (err) {
    if ((err as { status?: number }).status === 404) return null;
    throw err;
  }
}

/** Start (or, with retry, redo only the failed and flagged blocks). A finished one is returned as is. */
export const startTranslation = (documentId: string, retry = false, language: TargetLanguage = "en") =>
  api<Translation>(base(documentId, language), { method: "POST", json: { retry } });

export const isRunning = (t: Translation | null) => t?.status === "running" || t?.status === "pending";

/** Download needs the token, so it is fetched as a blob and saved through a temporary link. */
export async function downloadTranslation(
  documentId: string,
  format: "docx" | "md",
  title: string,
  language: TargetLanguage = "en",
): Promise<void> {
  const res = await apiFetch(`${API_URL}${base(documentId, language)}/download?format=${format}`, {
    headers: { Authorization: `Bearer ${await getToken()}` },
    cache: "no-store",
  });
  if (!res.ok) throw toApiError(res.status, await res.json().catch(() => null));
  const url = URL.createObjectURL(await res.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = `${title} (English).${format}`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export type SnippetTranslation = { chunk_id: string; source: string; translation: string; cached: boolean };

// One request per chunk per page load (hover cards open and close often).
const snippetCache = new Map<string, Promise<SnippetTranslation>>();

export function translateSnippet(chunkId: string, language: TargetLanguage = "en"): Promise<SnippetTranslation> {
  const key = `${chunkId}:${language}`;
  let pending = snippetCache.get(key);
  if (!pending) {
    pending = api<SnippetTranslation>("/translations/snippet", {
      method: "POST",
      json: { chunk_id: chunkId, target_language: language },
    });
    pending.catch(() => snippetCache.delete(key)); // a failure can be retried
    snippetCache.set(key, pending);
  }
  return pending;
}

// --- company glossary (admins add terms; everyone's translations use them) -------------------

export type GlossaryTerm = { id: string | null; source_term: string; target_term: string; company: boolean };

export const listGlossary = (language: TargetLanguage = "en") =>
  api<{ target_language: TargetLanguage; terms: GlossaryTerm[] }>(`/glossary?language=${language}`);

export const addGlossaryTerm = (source: string, target: string, language: TargetLanguage = "en") =>
  api<GlossaryTerm>("/glossary", {
    method: "POST",
    json: { source_term: source, target_term: target, target_language: language },
  });

export const deleteGlossaryTerm = (id: string) => api<void>(`/glossary/${id}`, { method: "DELETE" });
