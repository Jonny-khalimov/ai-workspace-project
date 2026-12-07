-- =============================================================================
-- Step 5: smart chunking
--   * chunk metadata columns (type, heading path, page range, sizes)
--   * chunk_count on documents, new processing stages
-- embedding and content_morphs stay empty until Steps 6 and 7.
-- =============================================================================

-- page_number -> page_start: a chunk can span pages, so it now has a start AND an end.
-- Renaming (instead of adding page_start next to page_number) avoids two columns that
-- mean the same thing. Nothing reads page_number yet, so the rename is safe.
alter table public.chunks rename column page_number to page_start;

alter table public.chunks
  add column chunk_type     text not null default 'text' check (chunk_type in ('text', 'table')),
  add column heading_path   text[] not null default '{}',  -- e.g. {취업규칙,"제3장 휴가","제10조(연차휴가)"}
  add column page_end       integer,
  add column char_count     integer check (char_count >= 0),
  add column token_estimate integer check (token_estimate >= 0),
  add constraint chunks_page_range check (page_end is null or page_start is null or page_end >= page_start);

-- One chunk per position per document. Saving deletes the old chunks first (same
-- transaction), so reprocessing replaces chunks instead of duplicating them.
create unique index chunks_document_index_key on public.chunks (document_id, chunk_index);

alter table public.documents add column chunk_count integer check (chunk_count >= 0);

-- New pipeline stages: ... parsing -> saving -> chunking -> saving_chunks -> ready
alter table public.documents drop constraint documents_processing_stage_check;
alter table public.documents add constraint documents_processing_stage_check
  check (processing_stage in ('uploading', 'downloading', 'parsing', 'saving', 'chunking', 'saving_chunks'));
