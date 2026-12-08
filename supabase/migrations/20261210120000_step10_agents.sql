-- =============================================================================
-- Step 10: agent features with human approval
--   1. agent_checkpoints schema: LangGraph's Postgres checkpointer (backend only)
--   2. agent_runs:    one agent run per chat message (status + steps, for the UI and debugging)
--   3. agent_actions: email / calendar actions waiting for approval = the AUDIT LOG
--   4. agent_reports: saved 보고서 drafts (rendered to .docx on download)
--   5. document_summaries: cached map-reduce summaries, keyed by document version + focus
--   6. org_member_emails(): the recipient allowlist (own organization only)
--
-- Who may write: users can only READ their own rows (RLS). Every INSERT/UPDATE is done by
-- the backend after it checked ownership and validated the data (allowlist!). Otherwise a
-- user could call the public API and set their own action to "approved" with any recipient,
-- or rewrite the audit log.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. LangGraph checkpoints
-- The checkpointer creates its tables itself (AsyncPostgresSaver.setup(), run by the API at
-- startup) inside this schema: its connection uses `search_path=agent_checkpoints`.
-- The schema is NOT in the API's exposed schemas (supabase/config: api.schemas), and the
-- API roles get no privileges, so checkpoints (which contain the agent's messages) are
-- never readable through the public API.
-- -----------------------------------------------------------------------------

create schema if not exists agent_checkpoints;
revoke all on schema agent_checkpoints from public, anon, authenticated;
alter default privileges in schema agent_checkpoints revoke all on tables from public, anon, authenticated;

-- -----------------------------------------------------------------------------
-- 2. agent_runs
-- id is also the LangGraph thread id: checkpoints of a run are found by it.
-- -----------------------------------------------------------------------------

create table public.agent_runs (
  id               uuid primary key default gen_random_uuid(),
  org_id           uuid not null references public.organizations (id) on delete cascade,
  user_id          uuid not null references public.profiles (id) on delete cascade,
  conversation_id  uuid not null references public.conversations (id) on delete cascade,
  question         text not null check (char_length(question) <= 2000),
  status           text not null default 'running'
                   check (status in ('running', 'waiting_approval', 'complete', 'rejected',
                                     'failed', 'timeout', 'step_limit', 'stopped')),
  -- [{tool, label, args_summary, duration_ms, ok, error}] (no email bodies)
  steps            jsonb not null default '[]'::jsonb,
  llm_calls        integer not null default 0 check (llm_calls >= 0),
  models           text[] not null default '{}',
  error            text,
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now()
);

create index agent_runs_user_created_idx on public.agent_runs (user_id, created_at desc);
create index agent_runs_conversation_idx on public.agent_runs (conversation_id);

create trigger agent_runs_set_updated_at
  before update on public.agent_runs
  for each row execute function public.set_updated_at();

-- -----------------------------------------------------------------------------
-- 3. agent_actions (audit log)
-- -----------------------------------------------------------------------------

create table public.agent_actions (
  id                uuid primary key,  -- uuid5(run id, tool call id): the same call never creates two actions
  run_id            uuid not null references public.agent_runs (id) on delete cascade,
  org_id            uuid not null references public.organizations (id) on delete cascade,
  user_id           uuid not null references public.profiles (id) on delete cascade,
  type              text not null check (type in ('send_email', 'create_calendar_event')),
  proposed_payload  jsonb not null,  -- what the agent proposed
  final_payload     jsonb,           -- what the user approved (maybe edited)
  status            text not null default 'pending'
                    check (status in ('pending', 'approved', 'rejected', 'expired', 'executed', 'failed')),
  expires_at        timestamptz not null,
  decided_at        timestamptz,
  executed_at       timestamptz,
  result            jsonb,  -- e.g. {"message_id": ..., "recipients": 2} or {"ics_filename": ...}
  error             text,
  created_at        timestamptz not null default now(),
  check (expires_at > created_at)
);

create index agent_actions_user_created_idx on public.agent_actions (user_id, created_at desc);
create index agent_actions_run_idx on public.agent_actions (run_id);

-- -----------------------------------------------------------------------------
-- 4. agent_reports
-- -----------------------------------------------------------------------------

create table public.agent_reports (
  id               uuid primary key default gen_random_uuid(),
  org_id           uuid not null references public.organizations (id) on delete cascade,
  user_id          uuid not null references public.profiles (id) on delete cascade,
  run_id           uuid references public.agent_runs (id) on delete set null,
  topic            text not null,
  title            text not null,
  sections         jsonb not null,  -- {"overview": ..., "current": ..., ...} with [n] citations
  markdown         text not null,
  citations        jsonb not null default '[]'::jsonb,
  created_at       timestamptz not null default now()
);

create index agent_reports_user_created_idx on public.agent_reports (user_id, created_at desc);

-- -----------------------------------------------------------------------------
-- 5. document_summaries (cache)
-- Key = (document, its updated_at, focus): reprocessing a document changes updated_at, so
-- the old summary is simply never found again (and removed with the document).
-- -----------------------------------------------------------------------------

create table public.document_summaries (
  document_id          uuid not null references public.documents (id) on delete cascade,
  document_updated_at  timestamptz not null,
  focus                text not null default '',  -- normalized (lowercase, single spaces)
  org_id               uuid not null,
  team_id              uuid not null,
  summary              text not null,  -- markers [n] point at chunk_ids[n-1]
  chunk_ids            uuid[] not null,
  chunk_count          integer not null check (chunk_count >= 0),
  partial              boolean not null default false,  -- bigger than SUMMARY_MAX_CHUNKS
  model                text,
  created_at           timestamptz not null default now(),
  primary key (document_id, document_updated_at, focus),
  foreign key (team_id, org_id) references public.teams (id, org_id) on delete cascade
);

-- -----------------------------------------------------------------------------
-- RLS: read your own rows (runs, actions, reports) / your team's rows (summaries).
-- No insert/update/delete policies and no write grants: only the backend writes.
-- -----------------------------------------------------------------------------

alter table public.agent_runs         enable row level security;
alter table public.agent_actions      enable row level security;
alter table public.agent_reports      enable row level security;
alter table public.document_summaries enable row level security;

create policy "users can view their own agent runs"
  on public.agent_runs for select to authenticated
  using (user_id = (select auth.uid()));

create policy "users can view their own agent actions"
  on public.agent_actions for select to authenticated
  using (user_id = (select auth.uid()));

create policy "users can view their own reports"
  on public.agent_reports for select to authenticated
  using (user_id = (select auth.uid()));

create policy "team members can view document summaries"
  on public.document_summaries for select to authenticated
  using (
    org_id = (select public.current_org_id())
    and team_id in (select public.current_team_ids())
  );

revoke all on public.agent_runs, public.agent_actions, public.agent_reports, public.document_summaries
  from anon, authenticated;
grant select on public.agent_runs, public.agent_actions, public.agent_reports, public.document_summaries
  to authenticated;

-- -----------------------------------------------------------------------------
-- 6. Recipient allowlist
-- Every member (not only admins, unlike org_members()) may see the names and emails of
-- people in their OWN organization: that is who the agent may email.
-- -----------------------------------------------------------------------------

create function public.org_member_emails()
returns table (user_id uuid, full_name text, email text)
language sql
stable
security definer
set search_path = ''
as $$
  select p.id, p.full_name, u.email::text
  from public.profiles p
  join auth.users u on u.id = p.id
  where p.org_id = public.current_org_id() and u.email is not null
  order by p.full_name nulls last, u.email;
$$;

revoke execute on function public.org_member_emails() from public, anon;
grant execute on function public.org_member_emails() to authenticated;
