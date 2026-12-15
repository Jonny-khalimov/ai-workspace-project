-- =============================================================================
-- Feature 3: meeting assistant (audio -> transcript -> Korean minutes + action items).
--   1. meetings: one row per recording, with the same visibility rules as documents
--   2. meeting_jobs / meeting_audio_chunks: the resumable background job (backend only)
--   3. transcript_segments, meeting_minutes (versions), action_items
--   4. documents.meeting_id: the search-index entry of a meeting, so chat, search, citations,
--      translation and the agent tools work on meetings without new code paths
--   5. Storage bucket "meetings" (private)
--   6. activity: meeting_processed / meeting_failed, visible to the meeting's creator
--   7. audio seconds in llm_calls and in the daily quota counters (speech-to-text limits)
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. Meetings
-- owner_id null = team meeting, owner_id = uid = private to its creator (same as documents).
-- Identity, consent, path and retention columns have NO update grant: nobody can rewrite who
-- confirmed the recording consent, or when. The pipeline writes status columns AS THE CREATOR.
-- -----------------------------------------------------------------------------

create table public.meetings (
  id                   uuid primary key default gen_random_uuid(),
  org_id               uuid not null references public.organizations (id) on delete cascade,
  team_id              uuid not null,
  owner_id             uuid references public.profiles (id) on delete cascade,
  title                text not null check (char_length(title) between 1 and 200),
  meeting_date         date not null,  -- a calendar day in Asia/Seoul
  -- [{"member_id": uuid | null, "name": text}]: organization members and/or free-text names
  participants         jsonb not null default '[]'::jsonb check (jsonb_typeof(participants) = 'array'),
  audio_path           text,           -- null after the audio was deleted
  audio_format         text not null check (audio_format in ('m4a', 'mp3', 'wav', 'webm', 'ogg')),
  audio_size           bigint check (audio_size >= 0),
  duration_s           double precision check (duration_s >= 0),
  language             text not null default 'ko' check (char_length(language) between 2 and 8),
  status               text not null default 'uploading'
                         check (status in ('uploading', 'processing', 'ready', 'failed')),
  processing_stage     text check (processing_stage in (
                         'queued', 'converting', 'transcribing', 'diarizing', 'writing_minutes', 'indexing')),
  chunks_total         integer not null default 0 check (chunks_total >= 0),
  chunks_done          integer not null default 0 check (chunks_done >= 0),
  waiting_until        timestamptz,    -- set while the job waits for a free-tier limit
  error_code           text check (char_length(error_code) <= 40),
  speaker_source       text check (speaker_source in ('audio', 'text', 'none')),  -- how speakers were found
  consent_confirmed_by uuid references public.profiles (id) on delete set null,
  consent_confirmed_at timestamptz not null default now(),
  audio_delete_after   timestamptz not null default now() + interval '30 days',
  audio_deleted_at     timestamptz,
  created_by           uuid references public.profiles (id) on delete set null,
  created_at           timestamptz not null default now(),
  updated_at           timestamptz not null default now(),
  foreign key (team_id, org_id) references public.teams (id, org_id) on delete cascade,
  check (owner_id is null or owner_id = created_by or created_by is null)
);

create index meetings_team_date_idx on public.meetings (org_id, team_id, meeting_date desc);
create index meetings_owner_idx on public.meetings (owner_id) where owner_id is not null;
create index meetings_audio_expiry_idx on public.meetings (audio_delete_after) where audio_path is not null;
create unique index meetings_audio_path_key on public.meetings (audio_path) where audio_path is not null;

create trigger meetings_set_updated_at before update on public.meetings
  for each row execute function public.set_updated_at();

alter table public.meetings enable row level security;

-- May the current user SEE this meeting? The same two rules as for documents.
create policy "team members can view team meetings, owners their private ones"
  on public.meetings for select to authenticated
  using (
    org_id = (select public.current_org_id())
    and (
      (owner_id is null and team_id in (select public.current_team_ids()))
      or owner_id = (select auth.uid())
    )
  );

-- You can only create a meeting as yourself, in a team you are in, confirming the consent yourself.
create policy "members can create meetings as themselves"
  on public.meetings for insert to authenticated
  with check (
    org_id = (select public.current_org_id())
    and team_id in (select public.current_team_ids())
    and created_by = (select auth.uid())
    and consent_confirmed_by = (select auth.uid())
    and (owner_id is null or owner_id = (select auth.uid()))
  );

create policy "members can update meetings they can see"
  on public.meetings for update to authenticated
  using (
    org_id = (select public.current_org_id())
    and (
      (owner_id is null and team_id in (select public.current_team_ids()))
      or owner_id = (select auth.uid())
    )
  )
  with check (
    org_id = (select public.current_org_id())
    and (
      (owner_id is null and team_id in (select public.current_team_ids()))
      or owner_id = (select auth.uid())
    )
  );

-- Deleting a whole meeting: its creator or an admin (the SELECT policy applies too, so an admin
-- can't delete, or even find, somebody's private meeting).
create policy "creators and admins can delete meetings"
  on public.meetings for delete to authenticated
  using (
    org_id = (select public.current_org_id())
    and (created_by = (select auth.uid()) or (select public.is_org_admin()))
  );

revoke all on public.meetings from public, anon, authenticated;
grant select, delete on public.meetings to authenticated;
grant insert (id, org_id, team_id, owner_id, title, meeting_date, participants, audio_path, audio_format,
              audio_size, language, consent_confirmed_by, created_by) on public.meetings to authenticated;
grant update (title, meeting_date, participants, audio_size, duration_s, status, processing_stage, chunks_total,
              chunks_done, waiting_until, error_code, speaker_source, updated_at) on public.meetings to authenticated;

-- -----------------------------------------------------------------------------
-- 2. The resumable job. No policies and no grants: only the backend reads these tables.
-- audio_url is a signed download URL that Storage created AS THE CREATOR (so their read rule was
-- checked). It lets a restarted server continue without the user's login and without a
-- service-role key. It is a secret link: that is why it lives here and not in public.meetings.
-- -----------------------------------------------------------------------------

create table public.meeting_jobs (
  meeting_id    uuid primary key references public.meetings (id) on delete cascade,
  audio_url     text not null,
  step          text not null default 'transcribe' check (step in ('transcribe', 'diarize', 'minutes', 'index', 'done')),
  answer_language text not null default 'ko' check (answer_language in ('ko', 'en')),
  attempts      integer not null default 0 check (attempts >= 0),  -- failures in a row (a quota wait is not one)
  run_after     timestamptz not null default now(),
  claimed_at    timestamptz,  -- heartbeat of the worker that has it; stale = the worker died
  created_at    timestamptz not null default now()
);
create index meeting_jobs_due_idx on public.meeting_jobs (run_after) where step <> 'done';
alter table public.meeting_jobs enable row level security;
revoke all on public.meeting_jobs from public, anon, authenticated;

-- One row per ~10-minute piece, written as soon as its transcription is back. After a crash the
-- job continues with the first piece that has no row.
create table public.meeting_audio_chunks (
  meeting_id  uuid not null references public.meetings (id) on delete cascade,
  idx         integer not null check (idx >= 0),
  start_s     double precision not null,
  end_s       double precision not null,
  segments    jsonb not null,  -- [{"start": s, "end": s, "text": "..."}], times within the whole recording
  language    text,
  model       text not null,
  created_at  timestamptz not null default now(),
  primary key (meeting_id, idx)
);
alter table public.meeting_audio_chunks enable row level security;
revoke all on public.meeting_audio_chunks from public, anon, authenticated;

-- -----------------------------------------------------------------------------
-- 3. Transcript, minutes, action items
-- Their policies ask "can you see the meeting?". The sub-select runs with the RLS of
-- public.meetings, so the visibility rule exists in exactly one place.
-- -----------------------------------------------------------------------------

create table public.transcript_segments (
  id                uuid primary key default gen_random_uuid(),
  meeting_id        uuid not null references public.meetings (id) on delete cascade,
  idx               integer not null check (idx >= 0),
  start_s           double precision not null check (start_s >= 0),
  end_s             double precision not null check (end_s >= start_s),
  speaker_label     text not null default '화자 1' check (char_length(speaker_label) between 1 and 60),
  speaker_member_id uuid references public.profiles (id) on delete set null,
  text              text not null,
  unique (meeting_id, idx)
);
alter table public.transcript_segments enable row level security;
create policy "whoever sees the meeting can use its transcript"
  on public.transcript_segments for all to authenticated
  using (exists (select 1 from public.meetings m where m.id = meeting_id))
  with check (exists (select 1 from public.meetings m where m.id = meeting_id));
revoke all on public.transcript_segments from public, anon, authenticated;
grant select, insert, delete on public.transcript_segments to authenticated;
grant update (speaker_label, speaker_member_id) on public.transcript_segments to authenticated;

-- Every save is a new version, so an edit can always be undone. created_by null = written by the AI.
create table public.meeting_minutes (
  id          uuid primary key default gen_random_uuid(),
  meeting_id  uuid not null references public.meetings (id) on delete cascade,
  version     integer not null check (version >= 1),
  data        jsonb not null,  -- validated by apps/meetings/minutes.py (Minutes)
  language    text not null check (language in ('ko', 'en')),
  created_by  uuid references public.profiles (id) on delete set null,
  created_at  timestamptz not null default now(),
  unique (meeting_id, version)
);
alter table public.meeting_minutes enable row level security;
create policy "whoever sees the meeting can read its minutes"
  on public.meeting_minutes for select to authenticated
  using (exists (select 1 from public.meetings m where m.id = meeting_id));
create policy "whoever sees the meeting can save a new version"
  on public.meeting_minutes for insert to authenticated
  with check (
    (created_by is null or created_by = (select auth.uid()))
    and exists (select 1 from public.meetings m where m.id = meeting_id)
  );
revoke all on public.meeting_minutes from public, anon, authenticated;
grant select, insert on public.meeting_minutes to authenticated;

create table public.action_items (
  id              uuid primary key default gen_random_uuid(),
  meeting_id      uuid not null references public.meetings (id) on delete cascade,
  position        integer not null default 0,
  owner_member_id uuid references public.profiles (id) on delete set null,
  owner_name      text check (char_length(owner_name) <= 100),
  task            text not null check (char_length(task) between 1 and 500),
  due_date        date,
  status          text not null default 'open' check (status in ('open', 'done')),
  segment_refs    integer[] not null default '{}',  -- transcript_segments.idx
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now()
);
create index action_items_meeting_idx on public.action_items (meeting_id, position);
create trigger action_items_set_updated_at before update on public.action_items
  for each row execute function public.set_updated_at();
alter table public.action_items enable row level security;
create policy "whoever sees the meeting can use its action items"
  on public.action_items for all to authenticated
  using (exists (select 1 from public.meetings m where m.id = meeting_id))
  with check (exists (select 1 from public.meetings m where m.id = meeting_id));
revoke all on public.action_items from public, anon, authenticated;
grant select, insert, update, delete on public.action_items to authenticated;

-- -----------------------------------------------------------------------------
-- 4. The search-index entry of a meeting is a documents row (no file of its own).
-- -----------------------------------------------------------------------------

alter table public.documents
  add column meeting_id uuid unique references public.meetings (id) on delete cascade;

-- RESTRICTIVE = applied on top of the existing policies: nobody can attach a document to a
-- meeting they can't see.
create policy "a meeting document needs access to the meeting"
  on public.documents as restrictive for all to authenticated
  using (true)
  with check (meeting_id is null or exists (select 1 from public.meetings m where m.id = meeting_id));

-- The admin document table lists uploaded files; meetings have their own page.
create or replace function public.admin_document_rows()
returns table (id uuid, team_id uuid, title text, status text, embedding_status text, injection_scan_status text,
               injection_flagged_chunks integer, error_message text, chunks bigint, created_at timestamptz,
               updated_at timestamptz)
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
  where d.org_id = public.current_org_id() and d.owner_id is null and d.meeting_id is null;
end;
$$;

-- A team that still has meetings can't be deleted (their audio would stay in Storage).
create or replace function public.guard_team_changes()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if tg_op = 'DELETE' then
    -- The whole organization is being deleted (ON DELETE CASCADE): allow.
    if not exists (select 1 from public.organizations where id = old.org_id) then
      return old;
    end if;
    if old.name = 'General' then
      raise exception 'general_team_protected' using errcode = 'P0001';
    end if;
    if (select count(*) from public.teams where org_id = old.org_id) <= 1 then
      raise exception 'last_team' using errcode = 'P0001';
    end if;
    if exists (select 1 from public.meetings where team_id = old.id) then
      raise exception 'team_has_meetings' using errcode = 'P0001';
    end if;
    -- Deleting would cascade to the documents but leave their files in Storage (and lose
    -- everyone's work by accident): documents must be deleted first.
    if exists (select 1 from public.documents where team_id = old.id) then
      raise exception 'team_has_documents' using errcode = 'P0001';
    end if;
    return old;
  end if;

  if old.name = 'General' and new.name is distinct from 'General' then
    raise exception 'general_team_protected' using errcode = 'P0001';
  end if;
  if new.org_id is distinct from old.org_id then
    raise exception 'team_org_immutable' using errcode = 'P0001';
  end if;
  return new;
end;
$$;
revoke execute on function public.guard_team_changes() from public, anon, authenticated;

-- -----------------------------------------------------------------------------
-- 5. Storage: {org}/{team}/{meeting}/audio.* or {org}/private/{owner}/{meeting}/audio.*
-- Every rule looks the exact path up in public.meetings, so a path that no meeting row names can't
-- be written or read at all.
-- -----------------------------------------------------------------------------

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('meetings', 'meetings', false, 52428800,
        array['audio/mp4', 'audio/mpeg', 'audio/wav', 'audio/webm', 'audio/ogg'])
on conflict (id) do nothing;

-- Read: whoever sees the meeting, until the retention date. After that date the audio is
-- unreadable at once, even if the file itself is removed a little later.
create function public.can_read_meeting_audio(object_name text)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1 from public.meetings m
    where m.audio_path = object_name
      and m.org_id = public.current_org_id()
      and m.audio_delete_after > now()
      and (
        (m.owner_id is null and m.team_id in (select public.current_team_ids()))
        or m.owner_id = auth.uid()
      )
  );
$$;

-- Write: only the creator, only while the meeting waits for its upload. Storage asks this when the
-- API requests the signed upload URL; the URL then works for exactly this path.
create function public.can_upload_meeting_audio(object_name text)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1 from public.meetings m
    where m.audio_path = object_name
      and m.org_id = public.current_org_id()
      and m.created_by = auth.uid()
      and m.status = 'uploading'
  );
$$;

-- Delete: the creator, or an admin of the organization (retention runs, deleting the organization).
create function public.can_delete_meeting_audio(object_name text)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1 from public.meetings m
    where m.audio_path = object_name
      and m.org_id = public.current_org_id()
      and (m.created_by = auth.uid() or public.is_org_admin())
  );
$$;
revoke execute on function public.can_read_meeting_audio(text) from public, anon;
revoke execute on function public.can_upload_meeting_audio(text) from public, anon;
revoke execute on function public.can_delete_meeting_audio(text) from public, anon;
grant execute on function public.can_read_meeting_audio(text) to authenticated;
grant execute on function public.can_upload_meeting_audio(text) to authenticated;
grant execute on function public.can_delete_meeting_audio(text) to authenticated;

create policy "members can listen to the audio of meetings they can see"
  on storage.objects for select to authenticated
  using (bucket_id = 'meetings' and public.can_read_meeting_audio(name));

-- Storage needs SELECT to delete a file. This gives it only DURING a delete request, so an admin
-- can remove an expired private recording without ever being able to download it.
create policy "meeting audio can be found while deleting it"
  on storage.objects for select to authenticated
  using (
    bucket_id = 'meetings'
    and storage.operation() like '%object.delete%'
    and public.can_delete_meeting_audio(name)
  );

create policy "creators can upload the audio of their new meeting"
  on storage.objects for insert to authenticated
  with check (bucket_id = 'meetings' and public.can_upload_meeting_audio(name));

create policy "creators and admins can delete meeting audio"
  on storage.objects for delete to authenticated
  using (bucket_id = 'meetings' and public.can_delete_meeting_audio(name));

-- -----------------------------------------------------------------------------
-- 6. Activity: the creator hears when a meeting is done or failed.
-- -----------------------------------------------------------------------------

alter table public.activity_events
  add column meeting_id uuid references public.meetings (id) on delete cascade,
  drop constraint activity_events_type_check,
  add constraint activity_events_type_check check (type in (
    'member_signed_up', 'member_logged_in', 'member_logged_out', 'member_deleted_profile',
    'signup_failed', 'login_failed', 'key_emailed', 'key_email_failed', 'key_revoked',
    'meeting_processed', 'meeting_failed')),
  alter column failed set expression as
    (type in ('signup_failed', 'login_failed', 'key_email_failed', 'meeting_failed'));

-- Meeting events are personal: a private meeting must not show up in the admins' list.
drop policy "admins can view their organization's activity" on public.activity_events;
create policy "admins see the organization's activity, creators their own meetings"
  on public.activity_events for select to authenticated
  using (
    org_id = (select public.current_org_id())
    and case when type in ('meeting_processed', 'meeting_failed')
             then user_id = (select auth.uid())
             else (select public.is_org_admin()) end
  );

-- -----------------------------------------------------------------------------
-- 7. Speech-to-text is limited (and priced) in seconds of audio, not in tokens.
-- -----------------------------------------------------------------------------

alter table public.llm_calls
  add column audio_seconds double precision not null default 0 check (audio_seconds >= 0);
alter table public.llm_quota_usage
  add column audio_seconds double precision not null default 0 check (audio_seconds >= 0);

-- A return type can't be altered: drop + create. The new argument has a default, so the API
-- version that is running now keeps working.
drop function public.llm_quota_add(text, text, date, integer, bigint);
create function public.llm_quota_add(
  p_provider text, p_model text, p_day date, p_requests integer, p_tokens bigint,
  p_audio_seconds double precision default 0
)
returns table (requests integer, tokens bigint, audio_seconds double precision)
language plpgsql
set search_path = ''
as $$
begin
  if p_requests < 0 or p_tokens < 0 or p_audio_seconds < 0 then
    raise exception 'invalid_quota_delta' using errcode = '22023';
  end if;

  -- Housekeeping, about once per 200 calls: counters older than 30 days are not needed.
  if random() < 0.005 then
    delete from public.llm_quota_usage where day < current_date - 30;
  end if;

  return query
  insert into public.llm_quota_usage as q (provider, model, day, requests, tokens, audio_seconds)
  values (p_provider, p_model, p_day, p_requests, p_tokens, p_audio_seconds)
  on conflict (provider, model, day) do update
    set requests = q.requests + excluded.requests,
        tokens = q.tokens + excluded.tokens,
        audio_seconds = q.audio_seconds + excluded.audio_seconds,
        updated_at = now()
  returning q.requests, q.tokens, q.audio_seconds;
end;
$$;
revoke execute on function public.llm_quota_add(text, text, date, integer, bigint, double precision)
  from public, anon, authenticated;
