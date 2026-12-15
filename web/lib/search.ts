/**
 * Typed call to the FastAPI POST /search endpoint (hybrid search + reranking).
 * Sends the user's Supabase access token; the backend searches as that user (RLS).
 */

import { api } from "@/lib/api";
import type { MeetingRef } from "@/lib/meetings";

export type HistoryMessage = { role: "user" | "assistant"; content: string };

export type SearchRequest = {
  query: string;
  team_id?: string; // omitted = all of the user's teams
  document_ids?: string[];
  history?: HistoryMessage[];
  top_k?: number;
  rewrite?: boolean | null; // null = automatic
  rerank?: boolean;
  debug?: boolean;
};

export type SearchScores = {
  keyword_rank: number | null;
  keyword_score: number | null;
  vector_rank: number | null;
  vector_similarity: number | null;
  rrf: number;
  article_boost: boolean;
  rerank: number | null; // 0-10
  rerank_reason: string | null;
};

export type SearchResult = {
  chunk_id: string;
  document_id: string;
  document_title: string;
  heading_path: string[];
  page_start: number | null;
  page_end: number | null;
  chunk_type: "text" | "table";
  chunk_index: number;
  content: string;
  matched_terms: string[];
  meeting: MeetingRef | null;
  scores: SearchScores;
};

export type RewriteStatus = "rewritten" | "cached" | "skipped_specific" | "disabled" | "failed";

export type SearchDebug = {
  keyword_terms: string[];
  article_refs: string[];
  addenda: boolean;
  vector_scan: "iterative_scan" | "ef_search" | null;
  keyword_hits: number;
  vector_hits: number;
  rewrite_error: string | null;
  rerank: {
    error?: string | null;
    sent?: number;
    scored?: number;
    prompt_tokens?: number;
    budget_tokens?: number;
    snippet_chars?: number;
  };
  candidates: SearchResult[];
};

export type SearchResponse = {
  query: string;
  standalone_query: string;
  keywords: string[];
  expanded_terms: string[];
  rewrite_status: RewriteStatus;
  mode: "hybrid" | "keyword" | "vector";
  reranked: boolean;
  has_relevant_results: boolean;
  results: SearchResult[];
  timings_ms: Record<string, number>;
  models: { rewrite: string | null; embedding: string | null; rerank: string | null };
  warnings: string[];
  debug: SearchDebug | null;
};

export const searchDocuments = (body: SearchRequest) => api<SearchResponse>("/search", { method: "POST", json: body });

/** "p.3" or "p.3–4", or null when the format has no pages (DOCX, HWP). */
export function pageLabel(start: number | null, end: number | null): string | null {
  if (start == null) return null;
  return end == null || end === start ? `p.${start}` : `p.${start}–${end}`;
}
