-- =============================================================================
-- Feature 2: English mode + document translation for foreign workers
--   1. profiles.answer_language (auto | ko | en): the language of AI answers, per user
--   2. Private "My documents": documents.owner_id / chunks.owner_id + owner-only RLS
--   3. document_translations: cached machine translations (per document version + language)
--   4. glossary_terms: company terms added by admins (on top of the built-in HR glossary)
--   5. translation_snippets: cached translations of citation snippets (hover cards)
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. Answer language preference
-- auto = answer in the language of the question (the old behaviour, so the default).
-- -----------------------------------------------------------------------------

alter table public.profiles
  add column answer_language text not null default 'auto' check (answer_language in ('auto', 'ko', 'en'));

-- The init schema allows users to UPDATE only full_name of their own row. Add this column too
-- (the row policy "users can update their own profile" still limits it to the user's own row).
grant update (answer_language) on public.profiles to authenticated;

-- -----------------------------------------------------------------------------
-- 2. Private documents
-- owner_id null  = a TEAM document (visible to the members of team_id, as before)
-- owner_id = uid = a PRIVATE document: visible ONLY to that user. Teammates and admins of the
--                  same company can't read it, and it is not part of team search.
-- team_id stays filled for private documents: it is only a technical anchor (the existing
-- foreign keys and indexes need it), never a reason to show the document to the team.
-- -----------------------------------------------------------------------------

alter table public.documents
  add column owner_id uuid references public.profiles (id) on delete cascade;
alter table public.chunks
  add column owner_id uuid;  -- copied from the document by a trigger (below); removed with it

create index documents_owner_idx on public.documents (owner_id) where owner_id is not null;
create index chunks_owner_idx on public.chunks (owner_id) where owner_id is not null;

-- Duplicate detection: per team for team documents, per owner for private documents
-- (uploading a team file again into "My documents" is allowed, and vice versa).
drop index public.documents_team_checksum_key;
create unique index documents_team_checksum_key
  on public.documents (team_id, checksum)
  where checksum is not null and owner_id is null;
create unique index documents_owner_checksum_key
  on public.documents (owner_id, checksum)
  where checksum is not null and owner_id is not null;

-- A chunk always has the owner of its document (the API never sets it itself), so the chunk
-- policies below can check the row without a join.
create function public.chunks_copy_owner()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if tg_op = 'UPDATE' then
    new.owner_id := old.owner_id;  -- never changes after insert
  else
    select d.owner_id into new.owner_id from public.documents d where d.id = new.document_id;
  end if;
  return new;
end;
$$;

revoke execute on function public.chunks_copy_owner() from public, anon, authenticated;

create trigger chunks_copy_owner
  before insert or update on public.chunks
  for each row execute function public.chunks_copy_owner();

-- Nobody can turn a team document into a private one (or back): without this, a team member
-- could "take" a team document by setting owner_id to themselves through the Supabase API.
create function public.documents_owner_immutable()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  if new.owner_id is distinct from old.owner_id then
    raise exception 'owner_id cannot be changed' using errcode = '42501';
  end if;
  return new;
end;
$$;

revoke execute on function public.documents_owner_immutable() from public, anon, authenticated;

create trigger documents_owner_immutable
  before update on public.documents
  for each row execute function public.documents_owner_immutable();

-- RLS: the team policies now cover TEAM documents only; a second policy gives the owner (and
-- only the owner) access to their private documents. Policies are OR-ed, so an admin who is
-- not the owner matches neither for someone else's private document.
drop policy "team members can access documents" on public.documents;
create policy "team members can access team documents"
  on public.documents for all to authenticated
  using (
    owner_id is null
    and org_id = (select public.current_org_id())
    and team_id in (select public.current_team_ids())
  )
  with check (
    owner_id is null
    and org_id = (select public.current_org_id())
    and team_id in (select public.current_team_ids())
  );

create policy "owners can access their private documents"
  on public.documents for all to authenticated
  using (owner_id = (select auth.uid()) and org_id = (select public.current_org_id()))
  with check (owner_id = (select auth.uid()) and org_id = (select public.current_org_id()));

drop policy "team members can access chunks" on public.chunks;
create policy "team members can access team chunks"
  on public.chunks for all to authenticated
  using (
    owner_id is null
    and org_id = (select public.current_org_id())
    and team_id in (select public.current_team_ids())
  )
  with check (
    owner_id is null
    and org_id = (select public.current_org_id())
    and team_id in (select public.current_team_ids())
  );

create policy "owners can access their private chunks"
  on public.chunks for all to authenticated
  using (owner_id = (select auth.uid()) and org_id = (select public.current_org_id()))
  with check (owner_id = (select auth.uid()) and org_id = (select public.current_org_id()));

-- Summaries (agent cache) were readable by the whole team. Now: readable when the document
-- itself is readable (the subquery runs under the documents policies above).
drop policy "team members can view document summaries" on public.document_summaries;
create policy "readers of the document can view its summaries"
  on public.document_summaries for select to authenticated
  using (exists (select 1 from public.documents d where d.id = document_id));

-- Storage: private files live under {org_id}/private/{user_id}/{document_id}/..., readable only
-- by that user. Team files keep {org_id}/{team_id}/{document_id}/... ("private" is never a team id).
create or replace function public.can_access_document_path(object_name text)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select
    (storage.foldername(object_name))[1] = (select public.current_org_id())::text
    and (
      (
        (storage.foldername(object_name))[2] = 'private'
        and (storage.foldername(object_name))[3] = auth.uid()::text
      )
      or exists (
        select 1
        from public.team_members tm
        join public.teams t on t.id = tm.team_id
        where tm.user_id = auth.uid()
          and t.id::text     = (storage.foldername(object_name))[2]
          and t.org_id::text = (storage.foldername(object_name))[1]
      )
    );
$$;

-- The admin dashboard's document table must not list other people's private documents.
create or replace function public.admin_document_rows()
returns table (
  id                        uuid,
  team_id                   uuid,
  title                     text,
  status                    text,
  embedding_status          text,
  injection_scan_status     text,
  injection_flagged_chunks  integer,
  error_message             text,
  chunks                    bigint,
  created_at                timestamptz,
  updated_at                timestamptz
)
language plpgsql
stable
security definer
set search_path = ''
as $$
begin
  if not public.is_org_admin() then
    raise exception 'not_admin' using errcode = '42501';
  end if;
  return query
  select d.id, d.team_id, d.title, d.status, d.embedding_status, d.injection_scan_status,
         d.injection_flagged_chunks, d.error_message,
         (select count(*) from public.chunks ch where ch.document_id = d.id),
         d.created_at, d.updated_at
  from public.documents d
  where d.org_id = public.current_org_id() and d.owner_id is null;
end;
$$;

-- -----------------------------------------------------------------------------
-- 3. Document translations (cache + job status)
-- Key = (document, document version, target language). The version is documents.updated_at:
-- reprocessing a document changes it, so an old translation is simply never found again.
-- -----------------------------------------------------------------------------

create table public.document_translations (
  id               uuid primary key default gen_random_uuid(),
  document_id      uuid not null references public.documents (id) on delete cascade,
  document_version timestamptz not null,
  target_language  text not null check (target_language ~ '^[a-z]{2}$'),
  org_id           uuid not null references public.organizations (id) on delete cascade,
  status           text not null default 'pending'
                   check (status in ('pending', 'running', 'done', 'partial', 'failed')),
  total_blocks     integer not null default 0 check (total_blocks >= 0),
  done_blocks      integer not null default 0 check (done_blocks >= 0),
  flagged_blocks   integer not null default 0 check (flagged_blocks >= 0),
  -- [{"order": 3, "type": "paragraph", "text": "...", "status": "done" | "flagged" | "failed",
  --   "missing_numbers": [...]}], same order values as the parsed document's blocks
  blocks           jsonb not null default '[]'::jsonb,
  estimated_calls  integer not null default 0 check (estimated_calls >= 0),
  llm_calls        integer not null default 0 check (llm_calls >= 0),
  tokens_in        integer not null default 0 check (tokens_in >= 0),
  tokens_out       integer not null default 0 check (tokens_out >= 0),
  cost_usd         numeric(14, 8) not null default 0 check (cost_usd >= 0),
  model            text,
  error            text check (char_length(error) <= 500),
  created_by       uuid references public.profiles (id) on delete set null,
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now(),
  unique (document_id, document_version, target_language)
);

create trigger document_translations_set_updated_at
  before update on public.document_translations
  for each row execute function public.set_updated_at();

-- Readable when the document is readable (team members for team documents, the owner for
-- private ones). Only the backend writes (no write grants): users can't plant fake translations.
alter table public.document_translations enable row level security;
create policy "readers of the document can view its translations"
  on public.document_translations for select to authenticated
  using (exists (select 1 from public.documents d where d.id = document_id));

revoke all on public.document_translations from anon, authenticated;
grant select on public.document_translations to authenticated;

-- -----------------------------------------------------------------------------
-- 4. Company glossary terms (admins add them; everyone in the company uses them)
-- -----------------------------------------------------------------------------

create table public.glossary_terms (
  id               uuid primary key default gen_random_uuid(),
  org_id           uuid not null references public.organizations (id) on delete cascade,
  target_language  text not null check (target_language ~ '^[a-z]{2}$'),
  source_term      text not null check (char_length(trim(source_term)) between 1 and 50),
  target_term      text not null check (char_length(trim(target_term)) between 1 and 100),
  created_by       uuid references public.profiles (id) on delete set null default auth.uid(),
  created_at       timestamptz not null default now(),
  unique (org_id, target_language, source_term)
);

alter table public.glossary_terms enable row level security;

create policy "members can view their company's glossary"
  on public.glossary_terms for select to authenticated
  using (org_id = (select public.current_org_id()));

create policy "admins can add glossary terms"
  on public.glossary_terms for insert to authenticated
  with check (org_id = (select public.current_org_id()) and (select public.is_org_admin()));

create policy "admins can delete glossary terms"
  on public.glossary_terms for delete to authenticated
  using (org_id = (select public.current_org_id()) and (select public.is_org_admin()));

revoke all on public.glossary_terms from anon, authenticated;
grant select, insert, delete on public.glossary_terms to authenticated;

-- -----------------------------------------------------------------------------
-- 5. Citation snippet translations (hover cards in English mode)
-- Backend-only cache: the API checks that the user can read the chunk (RLS) first.
-- -----------------------------------------------------------------------------

create table public.translation_snippets (
  chunk_id         uuid not null references public.chunks (id) on delete cascade,
  target_language  text not null check (target_language ~ '^[a-z]{2}$'),
  content_hash     text not null check (content_hash ~ '^[0-9a-f]{64}$'),
  translation      text not null,
  created_at       timestamptz not null default now(),
  primary key (chunk_id, target_language, content_hash)
);

alter table public.translation_snippets enable row level security;
revoke all on public.translation_snippets from anon, authenticated;
