-- =============================================================================
-- Step 6: embeddings + Korean keyword index
--   * embedding progress on documents (status, count, error)
--   * new processing stage 'indexing_keywords'
-- The chunks columns (content_morphs, tsv, embedding) and their indexes already exist
-- (init schema). Their choices are checked here and explained in comments.
-- =============================================================================

alter table public.documents
  add column embedding_status text not null default 'pending'
    check (embedding_status in ('pending', 'embedding', 'done', 'partial', 'failed')),
  add column embedded_chunks  integer not null default 0 check (embedded_chunks >= 0),
  add column embedding_error  text;

-- Pipeline: ... chunking -> saving_chunks -> indexing_keywords -> (status = ready) ->
-- embedding. Embedding runs AFTER the document is ready, so it is tracked by
-- embedding_status, not by processing_stage (which is null once a document is ready).
alter table public.documents drop constraint documents_processing_stage_check;
alter table public.documents add constraint documents_processing_stage_check
  check (processing_stage in
    ('uploading', 'downloading', 'parsing', 'saving', 'chunking', 'saving_chunks', 'indexing_keywords'));

-- HNSW operator class: chunks_embedding_hnsw_idx uses vector_cosine_ops (init schema),
-- and searches use the matching operator <=> (cosine distance). We store vectors
-- normalized to length 1, so cosine distance = 1 - inner product and vector_ip_ops (<#>)
-- would rank exactly the same, slightly cheaper. We keep cosine on purpose: it stays
-- correct even if a non-normalized vector ever slips in, and the speed difference is
-- tiny at our scale. Important: the query operator must match the index's operator
-- class, or Postgres cannot use the index.
comment on index public.chunks_embedding_hnsw_idx is
  'HNSW, vector_cosine_ops: query with ORDER BY embedding <=> $1. Vectors are L2-normalized.';

-- Keyword search: chunks_tsv_gin_idx (GIN on tsv) answers `tsv @@ tsquery`.
-- tsv = to_tsvector('simple', content_morphs): 'simple' only lowercases and splits on
-- spaces/punctuation (no stemming, no stop words; Postgres has no Korean config).
-- Kiwi already did the Korean work, so 'simple' is exactly what we want.
comment on index public.chunks_tsv_gin_idx is
  'GIN on tsv (simple config over Kiwi morphemes): query with tsv @@ to_tsquery(''simple'', ...).';
