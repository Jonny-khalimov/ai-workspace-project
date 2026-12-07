-- =============================================================================
-- Step 8: answers with citations, chat history, semantic answer cache
--   * messages: provider, status, cache_hit, metadata, feedback comment
--   * answer_cache: scoped to a SET of teams (team_ids), standalone query, embedding model,
--     cited document versions (for invalidation), TTL and hit counter; new RLS policy
-- =============================================================================

-- -----------------------------------------------------------------------------
-- messages
-- -----------------------------------------------------------------------------

alter table public.messages
  add column provider         text,
  add column status           text not null default 'complete'
    check (status in ('complete', 'stopped', 'error', 'not_found')),
  add column cache_hit        boolean not null default false,
  -- standalone query, retrieved chunk ids + scores, trimmed info, timings, langfuse trace id
  add column metadata         jsonb not null default '{}'::jsonb,
  add column feedback_comment text check (char_length(feedback_comment) <= 1000);

-- Loading one conversation in order, and the conversation list (newest first).
create index messages_conversation_created_idx on public.messages (conversation_id, created_at);
create index conversations_user_updated_idx on public.conversations (user_id, updated_at desc);

-- A new message moves its conversation to the top of the list.
create function public.touch_conversation()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  update public.conversations set updated_at = now() where id = new.conversation_id;
  return new;
end;
$$;

create trigger messages_touch_conversation
  after insert on public.messages
  for each row execute function public.touch_conversation();

-- -----------------------------------------------------------------------------
-- answer_cache
-- The init schema keyed an entry by ONE team. A question asked over "all my teams" uses a
-- SET of teams, and an answer from {A, B} must never be served to someone who is only in
-- A. So an entry now stores the exact team set, plus an order-independent text key for it.
-- The cache holds no data that cannot be rebuilt, so we simply empty it.
-- -----------------------------------------------------------------------------

drop policy "team members can access cached answers" on public.answer_cache;
truncate public.answer_cache;

alter table public.answer_cache drop column team_id;  -- also drops its (team_id, org_id) foreign key
alter table public.answer_cache rename column question_embedding to embedding;
alter index public.answer_cache_question_embedding_hnsw_idx rename to answer_cache_embedding_hnsw_idx;

alter table public.answer_cache
  add constraint answer_cache_org_id_fkey
    foreign key (org_id) references public.organizations (id) on delete cascade,
  add column team_ids           uuid[] not null check (cardinality(team_ids) > 0),
  add column team_scope         text not null,  -- sorted team ids joined by ","
  add column standalone_query   text,
  add column embedding_model    text not null,  -- vectors of different models are not comparable
  add column cited_document_ids uuid[] not null default '{}',
  add column document_versions  jsonb not null default '{}'::jsonb,  -- {document_id: updated_at}
  add column model              text,
  add column expires_at         timestamptz not null,
  add column hit_count          integer not null default 0 check (hit_count >= 0),
  add column last_hit_at        timestamptz;

alter table public.answer_cache alter column embedding set not null;

comment on column public.answer_cache.embedding is
  'Embedding of the STANDALONE query (after rewriting), not of the raw question.';

create index answer_cache_scope_idx on public.answer_cache (team_scope, embedding_model);
-- "Which cached answers cite this document?" (cleanup when a document changes).
create index answer_cache_cited_documents_idx on public.answer_cache using gin (cited_document_ids);

-- Visible only if EVERY team of the entry is one of the user's teams, in the user's company.
-- `<@` = "is contained in". An entry for {A, B} is invisible to a member of only A.
create policy "members of all its teams can access a cached answer"
  on public.answer_cache for all to authenticated
  using (
    org_id = (select public.current_org_id())
    and team_ids <@ array(select public.current_team_ids())
  )
  with check (
    org_id = (select public.current_org_id())
    and team_ids <@ array(select public.current_team_ids())
  );
