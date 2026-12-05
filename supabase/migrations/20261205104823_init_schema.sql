-- =============================================================================
-- Step 2: initial schema, signup trigger and Row Level Security (RLS)
-- =============================================================================

-- pgvector: the `vector` type for embeddings.
-- Installed into Supabase's `extensions` schema (Supabase's recommendation),
-- so we write `extensions.vector` below.
create extension if not exists vector with schema extensions;

-- -----------------------------------------------------------------------------
-- Tables
-- -----------------------------------------------------------------------------

create table public.organizations (
  id          uuid primary key default gen_random_uuid(),
  name        text not null,
  created_at  timestamptz not null default now()
);

create table public.profiles (
  id          uuid primary key references auth.users (id) on delete cascade,
  org_id      uuid not null references public.organizations (id) on delete cascade,
  full_name   text,
  role        text not null default 'member' check (role in ('admin', 'member')),
  created_at  timestamptz not null default now()
);

create table public.teams (
  id          uuid primary key default gen_random_uuid(),
  org_id      uuid not null references public.organizations (id) on delete cascade,
  name        text not null,
  created_at  timestamptz not null default now(),
  unique (org_id, name),
  -- Lets other tables reference (team_id, org_id) together, so a row can never
  -- point at a team that belongs to a different organization.
  unique (id, org_id)
);

create table public.team_members (
  team_id  uuid not null references public.teams (id) on delete cascade,
  user_id  uuid not null references public.profiles (id) on delete cascade,
  primary key (team_id, user_id)
);

create table public.documents (
  id             uuid primary key default gen_random_uuid(),
  org_id         uuid not null references public.organizations (id) on delete cascade,
  team_id        uuid not null,
  title          text not null,
  file_path      text,
  file_type      text,
  status         text not null default 'uploading'
                 check (status in ('uploading', 'processing', 'ready', 'failed')),
  error_message  text,
  page_count     integer,
  uploaded_by    uuid references public.profiles (id) on delete set null,
  created_at     timestamptz not null default now(),
  updated_at     timestamptz not null default now(),
  foreign key (team_id, org_id) references public.teams (id, org_id) on delete cascade
);

create table public.chunks (
  id              uuid primary key default gen_random_uuid(),
  document_id     uuid not null references public.documents (id) on delete cascade,
  org_id          uuid not null,
  team_id         uuid not null,
  content         text not null,
  -- Korean text split into morphemes (filled by kiwipiepy in a later step).
  content_morphs  text,
  -- Full-text search vector, computed by Postgres from content_morphs.
  tsv             tsvector generated always as
                  (to_tsvector('simple'::regconfig, coalesce(content_morphs, ''))) stored,
  embedding       extensions.vector(768),
  page_number     integer,
  section_title   text,
  chunk_index     integer not null,
  metadata        jsonb not null default '{}'::jsonb,
  created_at      timestamptz not null default now(),
  foreign key (team_id, org_id) references public.teams (id, org_id) on delete cascade
);

create table public.conversations (
  id          uuid primary key default gen_random_uuid(),
  org_id      uuid not null references public.organizations (id) on delete cascade,
  user_id     uuid not null references public.profiles (id) on delete cascade,
  title       text,
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now()
);

create table public.messages (
  id               uuid primary key default gen_random_uuid(),
  conversation_id  uuid not null references public.conversations (id) on delete cascade,
  role             text not null check (role in ('user', 'assistant', 'tool')),
  content          text not null,
  citations        jsonb,
  model            text,
  tokens_in        integer,
  tokens_out       integer,
  latency_ms       integer,
  cost_usd         numeric(12, 6),
  feedback         smallint check (feedback in (-1, 1)),
  created_at       timestamptz not null default now()
);

create table public.answer_cache (
  id                  uuid primary key default gen_random_uuid(),
  org_id              uuid not null,
  team_id             uuid not null,
  question            text not null,
  question_embedding  extensions.vector(768),
  answer              text not null,
  citations           jsonb,
  created_at          timestamptz not null default now(),
  foreign key (team_id, org_id) references public.teams (id, org_id) on delete cascade
);

-- -----------------------------------------------------------------------------
-- Indexes
-- -----------------------------------------------------------------------------

-- Vector similarity search (cosine distance).
create index chunks_embedding_hnsw_idx
  on public.chunks using hnsw (embedding extensions.vector_cosine_ops);
create index answer_cache_question_embedding_hnsw_idx
  on public.answer_cache using hnsw (question_embedding extensions.vector_cosine_ops);

-- Keyword (full-text) search.
create index chunks_tsv_gin_idx on public.chunks using gin (tsv);

-- Filtering by organization + team (used by every RLS check on these tables).
create index chunks_org_team_idx on public.chunks (org_id, team_id);
create index documents_org_team_idx on public.documents (org_id, team_id);

-- Lookups used by the RLS helper functions below.
create index team_members_user_id_idx on public.team_members (user_id);
create index profiles_org_id_idx on public.profiles (org_id);

-- -----------------------------------------------------------------------------
-- Keep updated_at current
-- -----------------------------------------------------------------------------

create function public.set_updated_at()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  new.updated_at := now();
  return new;
end;
$$;

create trigger documents_set_updated_at
  before update on public.documents
  for each row execute function public.set_updated_at();

create trigger conversations_set_updated_at
  before update on public.conversations
  for each row execute function public.set_updated_at();

-- -----------------------------------------------------------------------------
-- Signup trigger: every new user gets an organization, a "General" team,
-- an admin profile, and membership in "General".
-- -----------------------------------------------------------------------------

create function public.handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  new_org_id  uuid;
  new_team_id uuid;
begin
  insert into public.organizations (name)
  values (coalesce(nullif(trim(new.raw_user_meta_data ->> 'company_name'), ''), 'My Company'))
  returning id into new_org_id;

  insert into public.teams (org_id, name)
  values (new_org_id, 'General')
  returning id into new_team_id;

  insert into public.profiles (id, org_id, full_name, role)
  values (new.id, new_org_id, nullif(trim(new.raw_user_meta_data ->> 'full_name'), ''), 'admin');

  insert into public.team_members (team_id, user_id)
  values (new_team_id, new.id);

  return new;
end;
$$;

create trigger on_auth_user_created
  after insert on auth.users
  for each row execute function public.handle_new_user();

-- -----------------------------------------------------------------------------
-- RLS helper functions
--
-- SECURITY DEFINER: they run with the owner's rights, so they can read
-- profiles/team_members without triggering RLS again (which would otherwise
-- cause infinite recursion when a policy on profiles reads profiles).
-- search_path = '' so nobody can hijack them with a same-named object.
-- -----------------------------------------------------------------------------

create function public.current_org_id()
returns uuid
language sql
stable
security definer
set search_path = ''
as $$
  select org_id from public.profiles where id = auth.uid();
$$;

create function public.current_team_ids()
returns setof uuid
language sql
stable
security definer
set search_path = ''
as $$
  select team_id from public.team_members where user_id = auth.uid();
$$;

create function public.is_org_admin()
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1 from public.profiles where id = auth.uid() and role = 'admin'
  );
$$;

revoke execute on function public.current_org_id() from public, anon;
revoke execute on function public.current_team_ids() from public, anon;
revoke execute on function public.is_org_admin() from public, anon;
grant execute on function public.current_org_id() to authenticated;
grant execute on function public.current_team_ids() to authenticated;
grant execute on function public.is_org_admin() to authenticated;

-- The trigger function must never be callable through the API.
revoke execute on function public.handle_new_user() from public, anon, authenticated;

-- -----------------------------------------------------------------------------
-- Row Level Security
-- With RLS enabled and no matching policy, a table returns nothing.
-- `anon` (not logged in) has no policies at all, so it sees nothing.
-- Helper calls are wrapped in (select ...) so Postgres runs them once per
-- query instead of once per row.
-- -----------------------------------------------------------------------------

alter table public.organizations enable row level security;
alter table public.profiles      enable row level security;
alter table public.teams         enable row level security;
alter table public.team_members  enable row level security;
alter table public.documents     enable row level security;
alter table public.chunks        enable row level security;
alter table public.conversations enable row level security;
alter table public.messages      enable row level security;
alter table public.answer_cache  enable row level security;

-- organizations: see your own company; admins can rename it.
create policy "members can view their organization"
  on public.organizations for select to authenticated
  using (id = (select public.current_org_id()));

create policy "admins can update their organization"
  on public.organizations for update to authenticated
  using (id = (select public.current_org_id()) and (select public.is_org_admin()))
  with check (id = (select public.current_org_id()));

-- profiles: see colleagues in your company; edit only your own name.
create policy "members can view profiles in their organization"
  on public.profiles for select to authenticated
  using (org_id = (select public.current_org_id()));

create policy "users can update their own profile"
  on public.profiles for update to authenticated
  using (id = (select auth.uid()))
  with check (id = (select auth.uid()));

-- Column-level guard: users may only change full_name, never their own role or org.
revoke update on public.profiles from authenticated;
grant update (full_name) on public.profiles to authenticated;

-- teams: everyone in the company sees the team list; only admins manage it.
create policy "members can view teams in their organization"
  on public.teams for select to authenticated
  using (org_id = (select public.current_org_id()));

create policy "admins can create teams"
  on public.teams for insert to authenticated
  with check (org_id = (select public.current_org_id()) and (select public.is_org_admin()));

create policy "admins can update teams"
  on public.teams for update to authenticated
  using (org_id = (select public.current_org_id()) and (select public.is_org_admin()))
  with check (org_id = (select public.current_org_id()));

create policy "admins can delete teams"
  on public.teams for delete to authenticated
  using (org_id = (select public.current_org_id()) and (select public.is_org_admin()));

-- team_members: see memberships in your company; only admins add/remove people,
-- and only people and teams from their own company.
create policy "members can view memberships in their organization"
  on public.team_members for select to authenticated
  using (team_id in (select id from public.teams where org_id = (select public.current_org_id())));

create policy "admins can add team members"
  on public.team_members for insert to authenticated
  with check (
    (select public.is_org_admin())
    and team_id in (select id from public.teams where org_id = (select public.current_org_id()))
    and user_id in (select id from public.profiles where org_id = (select public.current_org_id()))
  );

create policy "admins can remove team members"
  on public.team_members for delete to authenticated
  using (
    (select public.is_org_admin())
    and team_id in (select id from public.teams where org_id = (select public.current_org_id()))
  );

-- documents, chunks, answer_cache: only members of the row's team (in your company)
-- can see or change them.
create policy "team members can access documents"
  on public.documents for all to authenticated
  using (
    org_id = (select public.current_org_id())
    and team_id in (select public.current_team_ids())
  )
  with check (
    org_id = (select public.current_org_id())
    and team_id in (select public.current_team_ids())
  );

create policy "team members can access chunks"
  on public.chunks for all to authenticated
  using (
    org_id = (select public.current_org_id())
    and team_id in (select public.current_team_ids())
  )
  with check (
    org_id = (select public.current_org_id())
    and team_id in (select public.current_team_ids())
  );

create policy "team members can access cached answers"
  on public.answer_cache for all to authenticated
  using (
    org_id = (select public.current_org_id())
    and team_id in (select public.current_team_ids())
  )
  with check (
    org_id = (select public.current_org_id())
    and team_id in (select public.current_team_ids())
  );

-- conversations and messages: private to the user who owns the conversation.
create policy "users can access their own conversations"
  on public.conversations for all to authenticated
  using (user_id = (select auth.uid()))
  with check (user_id = (select auth.uid()) and org_id = (select public.current_org_id()));

create policy "users can access messages in their own conversations"
  on public.messages for all to authenticated
  using (conversation_id in (select id from public.conversations where user_id = (select auth.uid())))
  with check (conversation_id in (select id from public.conversations where user_id = (select auth.uid())));
