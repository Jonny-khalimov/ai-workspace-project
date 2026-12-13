-- =============================================================================
-- Company invite links, emailed employee keys, and activity notifications for admins.
--   1. organizations.invite_id: the PUBLIC id in the sign-up link (not a secret, can be replaced)
--   2. worker_keys.email_*: was the key emailed to the worker?
--   3. worker_key_check(): also returns the key's id (so an event can name the invited person)
--   4. activity_events: what admins see under the bell; written only by the backend and triggers
--   5. handle_new_user(): records member_signed_up
--   6. trigger on auth.sessions: records member_logged_in
--   7. retention for activity_events
-- It only adds things, so the API version that is running now keeps working.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. Public invite id
-- Knowing it only tells you the company's name. Joining still needs the secret key. It is random
-- (80 bits), so nobody can list companies by counting, and it is not the organization's UUID.
-- `update ... set invite_id = default` makes a new one (the old link stops working).
-- -----------------------------------------------------------------------------

alter table public.organizations
  add column invite_id text not null unique
    default left(encode(sha256(gen_random_uuid()::text::bytea), 'hex'), 20)
    check (invite_id ~ '^[0-9a-f]{20}$'),
  -- Email the admins when a sign-up fails. Off by default: the bell already shows it.
  add column notify_failed_signups boolean not null default false;

-- -----------------------------------------------------------------------------
-- 2. Delivery status of the key email. Written by the backend only (no column grant), so an admin
-- can't mark a key "sent" by hand. null = made before keys were emailed.
-- -----------------------------------------------------------------------------

alter table public.worker_keys
  add column email_status text check (email_status in ('pending', 'sent', 'failed')),
  add column email_error  text check (char_length(email_error) <= 40),
  add column emailed_at   timestamptz;

-- -----------------------------------------------------------------------------
-- 3. The pre-check also returns which key it was. A return type can't be altered: drop + create.
-- -----------------------------------------------------------------------------

drop function public.worker_key_check(text, text, text);
create function public.worker_key_check(p_key text, p_email text, p_company text)
returns table (reason text, org_id uuid, key_id uuid)
language sql
security definer
set search_path = ''
as $$
  select f.reason, f.org_id, f.key_id from public.find_worker_key(p_key, p_email, p_company) f;
$$;
revoke execute on function public.worker_key_check(text, text, text) from public, anon, authenticated;

-- -----------------------------------------------------------------------------
-- 4. Activity events
-- user_id  = the member it is about (for key events: the admin who did it)
-- email    = only for people who are not members, already masked (h***@example.com). A member's
--            address is never copied here, so deleting the account leaves no address behind.
-- reason   = exact code (key_expired, email_mismatch, ...), only admins ever see it
-- source   = who says so: 'server' / 'database' = checked by us, 'client' = reported by the
--            visitor's browser and NOT provable (failed logins happen between browser and Supabase)
-- -----------------------------------------------------------------------------

create table public.activity_events (
  id             uuid primary key default gen_random_uuid(),
  created_at     timestamptz not null default now(),
  org_id         uuid not null references public.organizations (id) on delete cascade,
  type           text not null check (type in (
                   'member_signed_up', 'member_logged_in', 'member_logged_out', 'member_deleted_profile',
                   'signup_failed', 'login_failed', 'key_emailed', 'key_email_failed', 'key_revoked')),
  failed         boolean not null generated always as
                   (type in ('signup_failed', 'login_failed', 'key_email_failed')) stored,
  user_id        uuid references public.profiles (id) on delete set null,
  worker_key_id  uuid references public.worker_keys (id) on delete set null,
  email          text check (char_length(email) <= 254),
  reason         text check (char_length(reason) <= 40),
  source         text not null default 'server' check (source in ('server', 'database', 'client')),
  user_agent     text check (char_length(user_agent) <= 300),
  request_id     text check (char_length(request_id) <= 64)
);

create index activity_events_org_created_idx on public.activity_events (org_id, created_at desc);
create index activity_events_created_idx on public.activity_events (created_at);

alter table public.activity_events enable row level security;

create policy "admins can view their organization's activity"
  on public.activity_events for select to authenticated
  using (org_id = (select public.current_org_id()) and (select public.is_org_admin()));

-- No insert/update/delete for anyone: an admin can't forge or hide events either.
revoke all on public.activity_events from public, anon, authenticated;
grant select on public.activity_events to authenticated;

-- "Mark all as read": everything up to this time is read. One timestamp per admin, not one row
-- per admin and event.
alter table public.profiles add column activity_read_at timestamptz not null default now();
grant update (activity_read_at) on public.profiles to authenticated;

-- For the triggers. NEVER raises: logging must not be able to block a sign-up or a login.
create function public.add_activity_event(
  p_org uuid, p_type text, p_user uuid default null, p_worker_key uuid default null, p_user_agent text default null
)
returns void
language plpgsql
security definer
set search_path = ''
as $$
begin
  insert into public.activity_events (org_id, type, user_id, worker_key_id, source, user_agent)
  values (p_org, p_type, p_user, p_worker_key, 'database', left(p_user_agent, 300));

  -- Housekeeping, about once per 100 events: the 90-day limit also holds when nobody runs retention.
  if random() < 0.01 then
    delete from public.activity_events where created_at < now() - interval '90 days';
  end if;
exception when others then
  raise warning 'activity_event_failed type=% error=%', p_type, sqlerrm;
end;
$$;
revoke execute on function public.add_activity_event(uuid, text, uuid, uuid, text) from public, anon, authenticated;

-- -----------------------------------------------------------------------------
-- 5. Sign-up trigger: the same as in 20261213120000, plus ONE line (add_activity_event).
-- A refused sign-up can't be logged here: the exception also rolls back anything we write.
-- -----------------------------------------------------------------------------

create or replace function public.handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  meta        jsonb := coalesce(new.raw_user_meta_data, '{}'::jsonb);
  signup_type text := coalesce(nullif(trim(meta ->> 'signup_type'), ''), 'company');
  worker_key  text := nullif(trim(meta ->> 'worker_key'), '');
  full_name   text := nullif(trim(meta ->> 'full_name'), '');
  found_key   record;
  k           public.worker_keys;
  new_org_id  uuid;
  new_team_id uuid;
begin
  -- The old invite flow is gone: a leftover token must not silently create a company.
  if meta ? 'invite_token' or signup_type not in ('company', 'worker') then
    raise exception 'worker_key_invalid' using errcode = 'P0001';
  end if;

  if signup_type = 'worker' then
    select * into found_key from public.find_worker_key(worker_key, new.email, meta ->> 'company_name');
    if found_key.reason is distinct from 'ok' then
      raise exception 'worker_key_invalid' using errcode = 'P0001';
    end if;
    select * into k from public.worker_keys where id = found_key.key_id;

    insert into public.profiles (id, org_id, full_name, role)
    values (new.id, k.org_id, coalesce(full_name, k.full_name), k.role);

    insert into public.team_members (team_id, user_id)
    select t.id, new.id from public.teams t
    where t.id = any(k.team_ids) and t.org_id = k.org_id
    on conflict do nothing;

    -- Every chosen team was deleted meanwhile: General, never "no team".
    if not exists (select 1 from public.team_members where user_id = new.id) then
      insert into public.team_members (team_id, user_id)
      select id, new.id from public.teams where org_id = k.org_id and name = 'General'
      on conflict do nothing;
    end if;

    update public.worker_keys set used_by = new.id, used_at = now() where id = k.id;
    update auth.users set raw_user_meta_data = raw_user_meta_data - 'worker_key' where id = new.id;
    perform public.add_activity_event(k.org_id, 'member_signed_up', new.id, k.id);
    return new;  -- NO organization is created for a worker
  end if;

  -- Company sign-up: a key here is a mistake (or a probe). Same generic error.
  if worker_key is not null then
    raise exception 'worker_key_invalid' using errcode = 'P0001';
  end if;

  insert into public.organizations (name)
  values (coalesce(nullif(trim(meta ->> 'company_name'), ''), 'My Company'))
  returning id into new_org_id;

  insert into public.teams (org_id, name)
  values (new_org_id, 'General')
  returning id into new_team_id;

  insert into public.profiles (id, org_id, full_name, role)
  values (new.id, new_org_id, full_name, 'admin');

  insert into public.team_members (team_id, user_id)
  values (new_team_id, new.id);

  return new;
end;
$$;
revoke execute on function public.handle_new_user() from public, anon, authenticated;

-- -----------------------------------------------------------------------------
-- 6. Logins
-- Supabase Auth inserts ONE auth.sessions row per successful login (a token refresh only updates
-- it). A trigger there sees every login, also one that skips our web app, and no browser can fake
-- or suppress it. Clicking the email-confirmation link opens a session too, so it counts as a login.
-- -----------------------------------------------------------------------------

create function public.log_member_login()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_org uuid;
begin
  select org_id into v_org from public.profiles where id = new.user_id;
  if v_org is not null then
    perform public.add_activity_event(v_org, 'member_logged_in', new.user_id, null, new.user_agent);
  end if;
  return new;
exception when others then
  raise warning 'log_member_login_failed error=%', sqlerrm;
  return new;  -- a problem here must never block a login
end;
$$;
revoke execute on function public.log_member_login() from public, anon, authenticated;

create trigger on_auth_session_created
  after insert on auth.sessions
  for each row execute function public.log_member_login();

-- -----------------------------------------------------------------------------
-- 7. Retention (ACTIVITY_RETENTION_DAYS, default 90), run from POST /admin/retention/run.
-- -----------------------------------------------------------------------------

create function public.purge_old_activity(p_days integer)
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
  delete from public.activity_events
  where org_id = public.current_org_id() and created_at < now() - make_interval(days => p_days);
  get diagnostics v_deleted = row_count;
  return v_deleted;
end;
$$;
revoke execute on function public.purge_old_activity(integer) from public, anon;
grant execute on function public.purge_old_activity(integer) to authenticated;

-- Security log: failed logins for addresses that belong to no organization (operator only).
alter table public.security_events drop constraint security_events_type_check;
alter table public.security_events add constraint security_events_type_check check (type in (
  'canary_leak', 'blocked_recipient', 'injection_flagged', 'injection_action',
  'rate_limited', 'worker_key_failed', 'login_failed', 'account_deleted', 'organization_deleted',
  'retention_purge'));
