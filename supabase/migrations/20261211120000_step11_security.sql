-- =============================================================================
-- Step 11: security + production readiness
--   1. rate_limits + rate_limit_hit(): a Postgres-backed fixed-window rate limiter
--   2. security_events: canary hits, blocked recipients, flagged documents, ... (admin-readable)
--   3. prompt-injection scan status on documents; the risk flag on agent actions
--   4. answer_cache.created_by: so "delete my account" also deletes the questions I asked
--   5. retention: purge_old_conversations() (an admin runs it; off by default)
--   6. least privilege for `anon`: no table grants, no function grants except the invite preview
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. Rate limits
-- One row per (bucket, key, window). The API calls rate_limit_hit() with its OWN database role
-- (never through the public API): it inserts or increments the row in ONE statement, so two
-- requests at the same moment (two processes, two servers) can never both get the last slot.
-- -----------------------------------------------------------------------------

create table public.rate_limits (
  bucket        text not null check (char_length(bucket) between 1 and 64),
  key           text not null check (char_length(key) between 1 and 128),
  window_start  timestamptz not null,
  count         integer not null default 0 check (count >= 0),
  primary key (bucket, key, window_start)
);

create index rate_limits_window_idx on public.rate_limits (window_start);

alter table public.rate_limits enable row level security;
-- RLS on and NO policy: invisible to anon/authenticated even if a grant slipped in.
revoke all on public.rate_limits from public, anon, authenticated;

-- Count one hit. Returns whether it is allowed, the count in this window and the seconds until
-- the window ends (for the Retry-After header). Fixed windows aligned to the epoch:
-- window_s = 60 -> 12:00:00-12:00:59, 12:01:00-...
create function public.rate_limit_hit(p_bucket text, p_key text, p_limit integer, p_window_s integer)
returns table (allowed boolean, hits integer, retry_after_s integer)
language plpgsql
set search_path = ''
as $$
declare
  v_window timestamptz := to_timestamp(floor(extract(epoch from now()) / p_window_s) * p_window_s);
  v_count  integer;
begin
  if p_limit < 1 or p_window_s < 1 then
    raise exception 'invalid_rate_limit' using errcode = '22023';
  end if;

  insert into public.rate_limits as r (bucket, key, window_start, count)
  values (p_bucket, p_key, v_window, 1)
  on conflict (bucket, key, window_start) do update set count = r.count + 1
  returning r.count into v_count;

  -- Housekeeping, about once per 100 hits: drop windows that ended more than a day ago.
  if random() < 0.01 then
    delete from public.rate_limits where window_start < now() - interval '1 day' - make_interval(secs => p_window_s);
  end if;

  return query select
    v_count <= p_limit,
    v_count,
    greatest(1, ceil(extract(epoch from (v_window + make_interval(secs => p_window_s) - now())))::integer);
end;
$$;

revoke execute on function public.rate_limit_hit(text, text, integer, integer) from public, anon, authenticated;

-- -----------------------------------------------------------------------------
-- 2. Security events
-- Written only by the backend (its own role), after masking personal data. Admins read their
-- organization's events (RLS). Events without an organization (e.g. a failed invite by a
-- logged-out visitor) are only visible to the operator in the database.
-- -----------------------------------------------------------------------------

create table public.security_events (
  id          uuid primary key default gen_random_uuid(),
  created_at  timestamptz not null default now(),
  type        text not null check (type in (
                'canary_leak', 'blocked_recipient', 'injection_flagged', 'injection_action',
                'rate_limited', 'invite_failed', 'account_deleted', 'organization_deleted',
                'retention_purge')),
  severity    text not null default 'warning' check (severity in ('info', 'warning', 'critical')),
  org_id      uuid references public.organizations (id) on delete cascade,
  user_id     uuid references public.profiles (id) on delete set null,
  request_id  text,
  details     jsonb not null default '{}'::jsonb
);

create index security_events_org_created_idx on public.security_events (org_id, created_at desc);

alter table public.security_events enable row level security;

create policy "admins can view their organization's security events"
  on public.security_events for select to authenticated
  using (org_id = (select public.current_org_id()) and (select public.is_org_admin()));

revoke all on public.security_events from public, anon, authenticated;
grant select on public.security_events to authenticated;

-- -----------------------------------------------------------------------------
-- 3. Prompt-injection scan (Llama Prompt Guard 2)
-- Per chunk: metadata.injection_score / injection_flagged / injection_scan ('done'|'pending').
-- Per document: a summary, so lists can show the ⚠️ badge without reading every chunk.
--   pending  = not scanned yet, or the guard model was unavailable (rescan later)
--   scanning = a scan is running
--   done     = every chunk has a score
-- -----------------------------------------------------------------------------

alter table public.documents
  add column injection_scan_status text not null default 'pending'
    check (injection_scan_status in ('pending', 'scanning', 'done')),
  add column injection_flagged_chunks integer not null default 0 check (injection_flagged_chunks >= 0),
  add column injection_scanned_at timestamptz;

-- The approval card shows a warning, and the API demands an explicit acknowledgement, when the
-- run that proposed this action read a flagged (or not yet scanned) chunk.
alter table public.agent_actions
  add column risk jsonb;  -- null = no risk; {"flagged_chunks": n, "unscanned_chunks": m, "documents": [...]}

-- -----------------------------------------------------------------------------
-- 4. answer_cache.created_by
-- A cached answer stores the question someone asked. When that person deletes their account,
-- their questions must go too (the cache is only a speed-up, so deleting entries is safe).
-- The default fills it from the caller's token on insert (inserts run AS the user).
-- -----------------------------------------------------------------------------

alter table public.answer_cache
  add column created_by uuid default auth.uid() references public.profiles (id) on delete cascade;

-- -----------------------------------------------------------------------------
-- 5. Retention (optional, default off)
-- An admin runs it from the API (POST /admin/retention/run) with the configured number of days.
-- In production it would run daily from pg_cron or a scheduled worker (see SECURITY.md).
-- Conversations are private to their owner (RLS), so an admin can't delete them directly:
-- this function checks "is admin" itself and only touches the admin's own organization.
-- -----------------------------------------------------------------------------

create function public.purge_old_conversations(p_days integer)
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
  delete from public.conversations
  where org_id = public.current_org_id() and updated_at < now() - make_interval(days => p_days);
  get diagnostics v_deleted = row_count;
  return v_deleted;
end;
$$;

revoke execute on function public.purge_old_conversations(integer) from public, anon;
grant execute on function public.purge_old_conversations(integer) to authenticated;

-- -----------------------------------------------------------------------------
-- 6. Least privilege for `anon` (logged-out visitors with the publishable key)
-- Supabase grants every new table and function to anon by default. RLS already returned
-- no rows, but a missing policy on a future table would expose it. Now anon has NO table
-- privileges at all and may only call the two invite functions the invite page needs.
-- The audit test (tests/test_security_audit_integration.py) keeps it that way.
-- -----------------------------------------------------------------------------

revoke all on all tables in schema public from anon;
revoke all on all sequences in schema public from anon;
revoke execute on all functions in schema public from anon, public;

-- Functions the API roles really need (the revoke above also removed PUBLIC's default grant).
grant execute on function public.invite_token_hash(text) to anon, authenticated;
grant execute on function public.invite_preview(text) to anon, authenticated;
grant execute on function public.current_org_id() to authenticated;
grant execute on function public.current_team_ids() to authenticated;
grant execute on function public.is_org_admin() to authenticated;
grant execute on function public.can_access_document_path(text) to authenticated;
grant execute on function public.set_member_role(uuid, text) to authenticated;
grant execute on function public.org_members() to authenticated;
grant execute on function public.accept_invite(text) to authenticated;
grant execute on function public.org_member_emails() to authenticated;
grant execute on function public.purge_old_conversations(integer) to authenticated;
-- Trigger functions run as part of a write by `authenticated` (e.g. a new message touches its
-- conversation), so that role keeps EXECUTE; nobody calls them directly with any effect.
grant execute on function public.set_updated_at() to authenticated;
grant execute on function public.touch_conversation() to authenticated;

-- New tables / functions created by migrations (role postgres) are no longer granted to anon.
alter default privileges for role postgres in schema public revoke all on tables from anon;
alter default privileges for role postgres in schema public revoke all on sequences from anon;
alter default privileges for role postgres in schema public revoke execute on functions from anon, public;
