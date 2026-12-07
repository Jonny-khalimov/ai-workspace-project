-- =============================================================================
-- Step 4: document upload + text extraction
--   * new columns on documents (size, type, checksum, parsed JSON path, stage)
--   * private Storage bucket "documents" with RLS on its files
-- =============================================================================

-- -----------------------------------------------------------------------------
-- documents: new columns
-- -----------------------------------------------------------------------------

alter table public.documents
  add column file_size        bigint check (file_size >= 0),
  add column mime_type        text,
  add column checksum         text,  -- sha256 of the file bytes (hex)
  add column parsed_path      text,  -- Storage path of the ParsedDocument JSON
  add column processing_stage text
    check (processing_stage in ('uploading', 'downloading', 'parsing', 'saving'));

-- Duplicate detection: the same file (same checksum) only once per team.
-- UNIQUE (not just an index) so two parallel uploads of the same file can't
-- both win: the database itself refuses the second insert.
create unique index documents_team_checksum_key
  on public.documents (team_id, checksum)
  where checksum is not null;

-- -----------------------------------------------------------------------------
-- Storage bucket: PRIVATE (no public URLs; every read goes through RLS)
-- Object path: {org_id}/{team_id}/{document_id}/{safe_filename}
-- 50 MiB bucket limit; the API enforces the real 20 MB upload limit.
-- -----------------------------------------------------------------------------

insert into storage.buckets (id, name, public, file_size_limit)
values ('documents', 'documents', false, 52428800)
on conflict (id) do nothing;

-- True if the current user may touch this object path:
--   1st folder = the user's organization, and
--   2nd folder = a team of that organization the user is a member of.
-- security definer: reads team_members/teams without depending on their RLS.
create function public.can_access_document_path(object_name text)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select
    (storage.foldername(object_name))[1] = (select public.current_org_id())::text
    and exists (
      select 1
      from public.team_members tm
      join public.teams t on t.id = tm.team_id
      where tm.user_id = auth.uid()
        and t.id::text     = (storage.foldername(object_name))[2]
        and t.org_id::text = (storage.foldername(object_name))[1]
    );
$$;

revoke execute on function public.can_access_document_path(text) from public, anon;
grant execute on function public.can_access_document_path(text) to authenticated;

-- One policy per action. Without a matching policy, Storage refuses the action.
create policy "team members can read document files"
  on storage.objects for select to authenticated
  using (bucket_id = 'documents' and public.can_access_document_path(name));

create policy "team members can upload document files"
  on storage.objects for insert to authenticated
  with check (bucket_id = 'documents' and public.can_access_document_path(name));

-- Needed to overwrite (upsert) the parsed JSON when a document is reprocessed.
create policy "team members can update document files"
  on storage.objects for update to authenticated
  using (bucket_id = 'documents' and public.can_access_document_path(name))
  with check (bucket_id = 'documents' and public.can_access_document_path(name));

create policy "team members can delete document files"
  on storage.objects for delete to authenticated
  using (bucket_id = 'documents' and public.can_access_document_path(name));
