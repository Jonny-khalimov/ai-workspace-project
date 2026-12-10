-- =============================================================================
-- Feature 1: separate sign-up for company admins and workers, with per-worker secret keys.
--   1. worker_keys replaces invites: every key is bound to ONE person (name + email)
--   2. helpers: key canonical form + hash, company-name normalization
--   3. find_worker_key(): THE rule (valid + unused + not expired + not revoked + email + company)
--   4. worker_key_check() / worker_key_preview(): for the backend only (rate-limited there)
--   5. handle_new_user(): signup_type 'company' or 'worker'; a worker never creates an organization
--   6. remove the old invite functions; security event type 'worker_key_failed'
--
-- Why a NEW table instead of altering invites: an invite was "anyone who has the link", a key
-- is "this person, with this email". Every old row lacks the email it would need, so none of
-- them could be converted into a valid key. The good parts (hash only, single use, 7-day
-- expiry, revocation, RLS for admins) are kept as they were.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 0. Remove the invite system (local development data only: open links stop working)
-- -----------------------------------------------------------------------------

drop trigger if exists on_auth_user_updated_strip_invite on auth.users;
drop function if exists public.strip_invite_token();
drop function if exists public.accept_invite(text);
drop function if exists public.join_with_invite(uuid, text, text);
drop function if exists public.invite_preview(text);
drop function if exists public.invite_token_hash(text);
drop table if exists public.invites;

-- -----------------------------------------------------------------------------
-- 1. worker_keys
-- The key itself (e.g. 7KD-M4QX-9TPA) is shown to the admin ONCE; only its SHA-256 is stored.
-- -----------------------------------------------------------------------------

create table public.worker_keys (
  id           uuid primary key default gen_random_uuid(),
  org_id       uuid not null references public.organizations (id) on delete cascade,
  key_hash     text not null unique check (key_hash ~ '^[0-9a-f]{64}$'),
  full_name    text not null check (char_length(trim(full_name)) between 1 and 100),
  -- Stored lower-case, so the comparison at sign-up is case-insensitive.
  email        text not null check (email = lower(email) and email ~ '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$'
                                    and char_length(email) <= 254),
  role         text not null default 'member' check (role in ('admin', 'member')),
  team_ids     uuid[] not null check (cardinality(team_ids) between 1 and 50),
  created_by   uuid references public.profiles (id) on delete set null,
  created_at   timestamptz not null default now(),
  expires_at   timestamptz not null default now() + interval '7 days',
  revoked_at   timestamptz,
  used_by      uuid references public.profiles (id) on delete set null,
  used_at      timestamptz,
  constraint worker_keys_max_7_days check (expires_at <= created_at + interval '7 days')
);

create index worker_keys_org_created_idx on public.worker_keys (org_id, created_at desc);
create index worker_keys_org_email_idx on public.worker_keys (org_id, email);

alter table public.worker_keys enable row level security;

create policy "admins can view the keys of their organization"
  on public.worker_keys for select to authenticated
  using (org_id = (select public.current_org_id()) and (select public.is_org_admin()));

create policy "admins can create keys for their own teams"
  on public.worker_keys for insert to authenticated
  with check (
    org_id = (select public.current_org_id())
    and (select public.is_org_admin())
    and created_by = (select auth.uid())
    and team_ids <@ array(select id from public.teams where org_id = (select public.current_org_id()))
  );

create policy "admins can revoke keys of their organization"
  on public.worker_keys for update to authenticated
  using (org_id = (select public.current_org_id()) and (select public.is_org_admin()))
  with check (org_id = (select public.current_org_id()));

-- Columns: nobody can set used_by / used_at through the API (only the sign-up trigger does),
-- and an update can only set revoked_at.
revoke all on public.worker_keys from public, anon, authenticated;
grant select on public.worker_keys to authenticated;
grant insert (org_id, key_hash, full_name, email, role, team_ids, created_by, expires_at)
  on public.worker_keys to authenticated;
grant update (revoked_at) on public.worker_keys to authenticated;

-- -----------------------------------------------------------------------------
-- 2. Helpers (pure functions; the backend has the same logic in app/worker_keys.py and an
--    integration test checks that both give the same results)
-- -----------------------------------------------------------------------------

-- What the user typed -> 'ABC-DEFG-HJKM', or NULL if it can't be a key.
-- Lower case, missing dashes and spaces are forgiven. The alphabet has no 0/O/1/I/L.
create function public.canonical_worker_key(raw text)
returns text
language sql
immutable
set search_path = ''
as $$
  select case when k ~ '^[A-HJKMNP-Z2-9]{11}$'
              then substr(k, 1, 3) || '-' || substr(k, 4, 4) || '-' || substr(k, 8, 4) end
  from (select upper(regexp_replace(coalesce(raw, ''), '[-[:space:]]', '', 'g')) as k) s;
$$;

create function public.worker_key_hash(raw text)
returns text
language sql
immutable
set search_path = ''
as $$
  select encode(sha256(convert_to(public.canonical_worker_key(raw), 'UTF8')), 'hex');
$$;

-- '(주) 에이아이  워크스페이스' = '에이아이워크스페이스 주식회사' = '㈜에이아이워크스페이스'.
-- NFC first (the same Hangul can arrive as one syllable or as separate jamo, e.g. from macOS),
-- then lower case, remove every space, then the company-form markers.
create function public.normalize_company_name(name text)
returns text
language sql
immutable
set search_path = ''
as $$
  select replace(replace(replace(replace(
           regexp_replace(lower(normalize(coalesce(name, ''), nfc)), '[[:space:] ​　]+', '', 'g'),
         '(주)', ''), '（주）', ''), '㈜', ''), '주식회사', '');
$$;

-- -----------------------------------------------------------------------------
-- 3. The rule, in ONE place. Used by the pre-check and by the sign-up trigger.
-- Returns why it failed (for the security log ONLY: users always get one generic message)
-- and the key row when it is valid. FOR UPDATE: two sign-ups with the same key at the same
-- moment run one after the other, and the second one sees "used".
-- -----------------------------------------------------------------------------

create function public.find_worker_key(p_key text, p_email text, p_company text)
returns table (reason text, key_id uuid, org_id uuid)
language plpgsql
security definer
set search_path = ''
as $$
declare
  k        public.worker_keys;
  org_name text;
begin
  if public.canonical_worker_key(p_key) is null then
    return query select 'format'::text, null::uuid, null::uuid;
    return;
  end if;

  select * into k from public.worker_keys where key_hash = public.worker_key_hash(p_key) for update;
  if not found then
    return query select 'unknown'::text, null::uuid, null::uuid;
    return;
  end if;

  select name into org_name from public.organizations where id = k.org_id;

  return query select
    case
      when k.revoked_at is not null then 'revoked'
      when k.used_at is not null then 'used'
      when k.expires_at <= now() then 'expired'
      when k.email <> lower(trim(coalesce(p_email, ''))) then 'email'
      when public.normalize_company_name(p_company) = ''
        or public.normalize_company_name(p_company) <> public.normalize_company_name(org_name) then 'company'
      else 'ok'
    end,
    k.id,
    k.org_id;
end;
$$;

-- -----------------------------------------------------------------------------
-- 4. For the backend only. NOT granted to anon/authenticated: through Supabase's REST API
-- anyone could call them without our per-IP and per-prefix rate limits.
-- -----------------------------------------------------------------------------

-- Friendly form errors BEFORE the account is created. Read-only: the key stays unused.
create function public.worker_key_check(p_key text, p_email text, p_company text)
returns table (reason text, org_id uuid)
language sql
security definer
set search_path = ''
as $$
  select f.reason, f.org_id from public.find_worker_key(p_key, p_email, p_company) f;
$$;

-- The invite link (/invite/<key>) pre-fills the company name. Knowing the key is the
-- permission; anything but an open key returns nothing.
create function public.worker_key_preview(p_key text)
returns table (organization_name text)
language sql
stable
security definer
set search_path = ''
as $$
  select o.name
  from public.worker_keys k
  join public.organizations o on o.id = k.org_id
  where k.key_hash = public.worker_key_hash(p_key)
    and k.revoked_at is null and k.used_at is null and k.expires_at > now();
$$;

-- -----------------------------------------------------------------------------
-- 5. Sign-up trigger
-- raw_user_meta_data.signup_type:
--   'company' (or missing): creates the organization, the user is its admin. A key is refused.
--   'worker':               needs a valid key; joins the key's organization, teams and role.
-- Any failure raises, so Supabase Auth creates NO account: calling Auth directly with a bad
-- key fails exactly like the form does. The message is the same for every reason.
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

-- The key is used up: never keep it in the user's metadata (it would end up in every JWT).
-- handle_new_user removes it right after the insert; this BEFORE UPDATE trigger also catches
-- the metadata write Supabase Auth does after the insert, and any later attempt to put it back.
create function public.strip_signup_secrets()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  if new.raw_user_meta_data ?| array['worker_key', 'invite_token'] then
    new.raw_user_meta_data := new.raw_user_meta_data - 'worker_key' - 'invite_token';
  end if;
  return new;
end;
$$;

create trigger on_auth_user_updated_strip_secrets
  before update on auth.users
  for each row execute function public.strip_signup_secrets();

-- -----------------------------------------------------------------------------
-- 6. Grants and the security event type
-- -----------------------------------------------------------------------------

revoke execute on function public.canonical_worker_key(text) from public, anon, authenticated;
revoke execute on function public.worker_key_hash(text) from public, anon, authenticated;
revoke execute on function public.normalize_company_name(text) from public, anon, authenticated;
revoke execute on function public.find_worker_key(text, text, text) from public, anon, authenticated;
revoke execute on function public.worker_key_check(text, text, text) from public, anon, authenticated;
revoke execute on function public.worker_key_preview(text) from public, anon, authenticated;
revoke execute on function public.handle_new_user() from public, anon, authenticated;
revoke execute on function public.strip_signup_secrets() from public, anon, authenticated;

-- Failed key attempts (wrong email, wrong company, expired, ...). Old invite events are renamed.
alter table public.security_events drop constraint security_events_type_check;
update public.security_events set type = 'worker_key_failed' where type = 'invite_failed';
alter table public.security_events add constraint security_events_type_check check (type in (
  'canary_leak', 'blocked_recipient', 'injection_flagged', 'injection_action',
  'rate_limited', 'worker_key_failed', 'account_deleted', 'organization_deleted',
  'retention_purge'));
