-- =============================================================================
-- Step 13: monitoring dashboard + usage persistence
--   1. llm_calls: one row per model attempt made by the LLM gateway (no prompt/answer text)
--   2. llm_quota_usage + llm_quota_add(): per-model daily counters shared by every process
--   3. purge_old_llm_calls(): retention for llm_calls (an admin runs it with the other retention)
--   4. admin_answer_rows() / admin_document_rows(): what the admin dashboard aggregates
--   5. indexes for the dashboard's date-range queries
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. llm_calls
-- Written ONLY by the backend with its own database role (the gateway's batched usage writer),
-- never through the public API: anon/authenticated have no insert/update/delete grant and there
-- is no write policy. Admins read their organization's rows (RLS).
--
-- One row = one attempt at one model. A call that falls back from Gemini (429) to Groq (ok) is
-- two rows: gemini rate_limited attempt 1, groq ok attempt 2 fallback_used=true.
--
-- Foreign keys use ON DELETE SET NULL / CASCADE, and the writer looks ids up with sub-selects
-- (`(select id from ... where id = $1)`), so a row whose user or conversation was deleted while it
-- waited in the queue is still written (with null) instead of failing the whole batch.
-- message_id has no foreign key: the answer message is saved AFTER its LLM calls.
-- -----------------------------------------------------------------------------

create table public.llm_calls (
  id                  bigint generated always as identity primary key,
  created_at          timestamptz not null default now(),
  request_id          text check (char_length(request_id) <= 64),
  -- null only for calls outside any organization (e.g. a developer smoke-test script)
  org_id              uuid references public.organizations (id) on delete cascade,
  team_id             uuid references public.teams (id) on delete set null,
  user_id             uuid references public.profiles (id) on delete set null,  -- null = system job
  task                text not null check (char_length(task) between 1 and 32),
  provider            text not null check (char_length(provider) between 1 and 32),
  model               text not null check (char_length(model) between 1 and 128),
  -- stopped = the user pressed Stop while this model was streaming (tokens are estimates)
  status              text not null check (status in ('ok', 'error', 'timeout', 'rate_limited', 'stopped')),
  fallback_used       boolean not null default false,
  attempt             smallint not null default 1 check (attempt >= 1),
  tokens_in           integer not null default 0 check (tokens_in >= 0),
  tokens_out          integer not null default 0 check (tokens_out >= 0),
  latency_ms          integer not null default 0 check (latency_ms >= 0),
  estimated_cost_usd  numeric(14, 8) not null default 0 check (estimated_cost_usd >= 0),
  conversation_id     uuid references public.conversations (id) on delete set null,
  message_id          uuid,
  document_id         uuid references public.documents (id) on delete set null,
  -- error class name, {"synthetic": true} for demo rows. Never prompt or answer text.
  metadata            jsonb not null default '{}'::jsonb
);

create index llm_calls_org_created_idx on public.llm_calls (org_id, created_at);
create index llm_calls_request_idx on public.llm_calls (request_id);

alter table public.llm_calls enable row level security;

create policy "admins can view their organization's llm calls"
  on public.llm_calls for select to authenticated
  using (org_id = (select public.current_org_id()) and (select public.is_org_admin()));

revoke all on public.llm_calls from public, anon, authenticated;
grant select on public.llm_calls to authenticated;

-- -----------------------------------------------------------------------------
-- 2. Persistent daily quota counters
-- One row per (provider, model, day). `day` is the date in the PROVIDER's reset timezone
-- (Gemini: America/Los_Angeles, Groq: UTC), computed by the gateway. Every process (API, scripts,
-- eval runner) adds its usage with llm_quota_add(): one INSERT ... ON CONFLICT DO UPDATE, so two
-- processes adding at the same moment can never lose an increment (the row lock serializes them).
-- -----------------------------------------------------------------------------

create table public.llm_quota_usage (
  provider    text not null check (char_length(provider) between 1 and 32),
  model       text not null check (char_length(model) between 1 and 128),
  day         date not null,
  requests    integer not null default 0 check (requests >= 0),
  tokens      bigint not null default 0 check (tokens >= 0),
  updated_at  timestamptz not null default now(),
  primary key (provider, model, day)
);

alter table public.llm_quota_usage enable row level security;
-- RLS on and NO policy: backend only (the admin dashboard reads it through the API).
revoke all on public.llm_quota_usage from public, anon, authenticated;

-- Add deltas (0, 0 = just read) and return the new totals for that day.
create function public.llm_quota_add(
  p_provider text, p_model text, p_day date, p_requests integer, p_tokens bigint
)
returns table (requests integer, tokens bigint)
language plpgsql
set search_path = ''
as $$
begin
  if p_requests < 0 or p_tokens < 0 then
    raise exception 'invalid_quota_delta' using errcode = '22023';
  end if;

  -- Housekeeping, about once per 200 calls: counters older than 30 days are not needed.
  if random() < 0.005 then
    delete from public.llm_quota_usage where day < current_date - 30;
  end if;

  return query
  insert into public.llm_quota_usage as q (provider, model, day, requests, tokens)
  values (p_provider, p_model, p_day, p_requests, p_tokens)
  on conflict (provider, model, day) do update
    set requests = q.requests + excluded.requests,
        tokens = q.tokens + excluded.tokens,
        updated_at = now()
  returning q.requests, q.tokens;
end;
$$;

revoke execute on function public.llm_quota_add(text, text, date, integer, bigint) from public, anon, authenticated;

-- -----------------------------------------------------------------------------
-- 3. Retention for llm_calls (LLM_CALLS_RETENTION_DAYS, default 90)
-- Run from POST /admin/retention/run together with the conversation retention. Same pattern as
-- purge_old_conversations(): checks "is admin" itself and touches only the admin's organization.
-- -----------------------------------------------------------------------------

create function public.purge_old_llm_calls(p_days integer)
returns integer
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_deleted integer;
begin
  if not public.is_org_admin() then
    raise exception 'not_admin' using errcode = '42501';
  end if;
  if p_days < 1 then
    raise exception 'invalid_days' using errcode = '22023';
  end if;
  delete from public.llm_calls
  where org_id = public.current_org_id() and created_at < now() - make_interval(days => p_days);
  get diagnostics v_deleted = row_count;
  return v_deleted;
end;
$$;

revoke execute on function public.purge_old_llm_calls(integer) from public, anon;
grant execute on function public.purge_old_llm_calls(integer) to authenticated;

-- -----------------------------------------------------------------------------
-- 4. What the admin dashboard aggregates
-- Conversations and messages are PRIVATE to their owner (RLS), and documents are visible only to
-- team members. The dashboard needs organization-wide numbers, so these two functions run with
-- the owner's rights (SECURITY DEFINER) but:
--   * refuse anyone who is not an admin (the database checks it, not only the API),
--   * return only the caller's own organization (current_org_id() from the verified token),
--   * are read-only (STABLE) and limited to a date range.
-- The API aggregates on top of them through user_connection (as the admin).
-- -----------------------------------------------------------------------------

create function public.admin_answer_rows(p_from timestamptz, p_to timestamptz)
returns table (
  id                uuid,
  created_at        timestamptz,
  user_id           uuid,
  conversation_id   uuid,
  status            text,
  cache_hit         boolean,
  latency_ms        integer,
  cost_usd          numeric,
  tokens_in         integer,
  tokens_out        integer,
  feedback          smallint,
  feedback_comment  text,
  model             text,
  provider          text,
  metadata          jsonb,
  content           text,
  question          text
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
  if p_to <= p_from or p_to - p_from > interval '200 days' then
    raise exception 'invalid_range' using errcode = '22023';
  end if;
  return query
  select m.id, m.created_at, c.user_id, m.conversation_id, m.status, m.cache_hit, m.latency_ms, m.cost_usd,
         m.tokens_in, m.tokens_out, m.feedback, m.feedback_comment, m.model, m.provider, m.metadata, m.content,
         q.content as question
  from public.messages m
  join public.conversations c on c.id = m.conversation_id
  left join lateral (
    select u.content from public.messages u
    where u.conversation_id = m.conversation_id and u.role = 'user' and u.created_at <= m.created_at
    order by u.created_at desc
    limit 1
  ) q on true
  where c.org_id = public.current_org_id()
    and m.role = 'assistant'
    and m.created_at >= p_from and m.created_at < p_to;
end;
$$;

create function public.admin_document_rows()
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
  where d.org_id = public.current_org_id();
end;
$$;

revoke execute on function public.admin_answer_rows(timestamptz, timestamptz) from public, anon;
revoke execute on function public.admin_document_rows() from public, anon;
grant execute on function public.admin_answer_rows(timestamptz, timestamptz) to authenticated;
grant execute on function public.admin_document_rows() to authenticated;

-- -----------------------------------------------------------------------------
-- 5. Indexes for date-range dashboards
-- -----------------------------------------------------------------------------

create index messages_assistant_created_idx on public.messages (created_at) where role = 'assistant';
create index conversations_org_idx on public.conversations (org_id);
