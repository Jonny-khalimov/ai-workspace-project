-- =============================================================================
-- Step 9: column-level update rules, team management rules, invites, document-scoped cache
--   1. messages / conversations: the owner may only update SOME columns (feedback, title)
--   2. teams: "General" can't be renamed or deleted, the last team can't be deleted
--   3. roles: admins change roles through a function that keeps at least one admin
--   4. invites: hashed single-use tokens, 7-day expiry; signup with an invite joins the
--      inviter's organization instead of creating a new one
--   5. answer_cache: the key also includes the document scope
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. Column-level UPDATE grants
-- RLS decides WHICH ROWS a user may update ("messages in my own conversations").
-- Column privileges decide WHICH COLUMNS. Both must allow an UPDATE, so after this the
-- owner can rate an answer but can never rewrite its content, citations or model.
-- -----------------------------------------------------------------------------

revoke update on public.messages from authenticated, anon;
grant update (feedback, feedback_comment) on public.messages to authenticated;

-- Conversations: rename only. updated_at is also needed: the touch_conversation trigger
-- (runs as the user) moves a conversation to the top when a message is added.
revoke update on public.conversations from authenticated, anon;
grant update (title, updated_at) on public.conversations to authenticated;

-- -----------------------------------------------------------------------------
-- 2. Team rules (enforced for every caller: API, PostgREST, SQL)
-- The RLS policies from Step 2 already say "only admins of the organization may create,
-- rename or delete teams". This trigger adds the business rules.
-- -----------------------------------------------------------------------------

create function public.guard_team_changes()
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

create trigger teams_guard_changes
  before update or delete on public.teams
  for each row execute function public.guard_team_changes();

-- Team names: trimmed, 1-50 characters.
alter table public.teams
  add constraint teams_name_length check (char_length(trim(name)) between 1 and 50);

-- -----------------------------------------------------------------------------
-- 3. Roles and the member list
-- profiles.role has no UPDATE grant for users (Step 2), so the only way to change a role
-- is this SECURITY DEFINER function, which checks the rules itself.
-- -----------------------------------------------------------------------------

create function public.set_member_role(target_user uuid, new_role text)
returns void
language plpgsql
security definer
set search_path = ''
as $$
declare
  my_org uuid := public.current_org_id();
  old_role text;
begin
  if not public.is_org_admin() then
    raise exception 'not_admin' using errcode = '42501';
  end if;
  if new_role not in ('admin', 'member') then
    raise exception 'invalid_role' using errcode = '22023';
  end if;
  -- Lock the organization's profiles: two admins demoting each other at the same moment
  -- run one after the other, so the "last admin" check can't be raced.
  perform 1 from public.profiles where org_id = my_org for update;

  select role into old_role from public.profiles where id = target_user and org_id = my_org;
  if old_role is null then
    raise exception 'member_not_found' using errcode = 'P0002';
  end if;
  if old_role = 'admin' and new_role = 'member'
     and (select count(*) from public.profiles where org_id = my_org and role = 'admin') <= 1 then
    raise exception 'last_admin' using errcode = 'P0001';
  end if;
  update public.profiles set role = new_role where id = target_user;
end;
$$;

-- Admins only: everyone in the organization with email, role and teams.
-- (auth.users is not readable by API roles, so this needs SECURITY DEFINER.)
create function public.org_members()
returns table (user_id uuid, full_name text, email text, role text, created_at timestamptz, team_ids uuid[])
language sql
stable
security definer
set search_path = ''
as $$
  select p.id, p.full_name, u.email::text, p.role, p.created_at,
         coalesce(array_agg(tm.team_id) filter (where tm.team_id is not null), '{}')
  from public.profiles p
  join auth.users u on u.id = p.id
  left join public.team_members tm on tm.user_id = p.id
  where p.org_id = public.current_org_id() and public.is_org_admin()
  group by p.id, u.email
  order by p.created_at;
$$;

revoke execute on function public.set_member_role(uuid, text) from public, anon;
revoke execute on function public.org_members() from public, anon;
grant execute on function public.set_member_role(uuid, text) to authenticated;
grant execute on function public.org_members() to authenticated;

-- -----------------------------------------------------------------------------
-- 4. Invites
-- The link carries a random token; only its SHA-256 hash is stored, so a database leak
-- does not leak usable links. Single use, expires after 7 days, revocable.
-- -----------------------------------------------------------------------------

create table public.invites (
  id           uuid primary key default gen_random_uuid(),
  org_id       uuid not null references public.organizations (id) on delete cascade,
  token_hash   text not null unique check (token_hash ~ '^[0-9a-f]{64}$'),
  role         text not null default 'member' check (role in ('admin', 'member')),
  team_ids     uuid[] not null check (cardinality(team_ids) between 1 and 50),
  created_by   uuid references public.profiles (id) on delete set null,
  created_at   timestamptz not null default now(),
  expires_at   timestamptz not null default now() + interval '7 days',
  revoked_at   timestamptz,
  accepted_by  uuid references public.profiles (id) on delete set null,
  accepted_at  timestamptz,
  constraint invites_max_7_days check (expires_at <= created_at + interval '7 days')
);

create index invites_org_created_idx on public.invites (org_id, created_at desc);

alter table public.invites enable row level security;

create policy "admins can view invites of their organization"
  on public.invites for select to authenticated
  using (org_id = (select public.current_org_id()) and (select public.is_org_admin()));

create policy "admins can create invites for their own teams"
  on public.invites for insert to authenticated
  with check (
    org_id = (select public.current_org_id())
    and (select public.is_org_admin())
    and created_by = (select auth.uid())
    and team_ids <@ array(select id from public.teams where org_id = (select public.current_org_id()))
  );

create policy "admins can revoke invites"
  on public.invites for update to authenticated
  using (org_id = (select public.current_org_id()) and (select public.is_org_admin()))
  with check (org_id = (select public.current_org_id()));

-- Columns: users can never set accepted_by / accepted_at (only the join function does),
-- and an update can only set revoked_at.
revoke all on public.invites from anon, authenticated;
grant select on public.invites to authenticated;
grant insert (org_id, token_hash, role, team_ids, created_by, expires_at) on public.invites to authenticated;
grant update (revoked_at) on public.invites to authenticated;

create function public.invite_token_hash(token text)
returns text
language sql
immutable
set search_path = ''
as $$
  select encode(sha256(convert_to(token, 'UTF8')), 'hex');
$$;

-- What the invite page shows BEFORE login/signup. Works for anonymous visitors: knowing
-- the token is the permission. Returns nothing for an unknown token.
create function public.invite_preview(token text)
returns table (organization_name text, role text, team_names text[], expires_at timestamptz, status text)
language sql
stable
security definer
set search_path = ''
as $$
  select o.name,
         i.role,
         array(select t.name from public.teams t where t.id = any(i.team_ids) order by t.name),
         i.expires_at,
         case
           when i.revoked_at is not null then 'revoked'
           when i.accepted_at is not null then 'used'
           when i.expires_at <= now() then 'expired'
           else 'valid'
         end
  from public.invites i
  join public.organizations o on o.id = i.org_id
  where i.token_hash = public.invite_token_hash(token);
$$;

-- The one place that turns an invite into a membership. Used by the signup trigger (new
-- user) and by accept_invite() (existing, logged-in user). Never callable through the API.
create function public.join_with_invite(p_user uuid, p_token text, p_full_name text)
returns uuid
language plpgsql
security definer
set search_path = ''
as $$
declare
  inv public.invites;
  old_org uuid;
begin
  -- FOR UPDATE: two people opening the same link at once can't both use it.
  select * into inv from public.invites
  where token_hash = public.invite_token_hash(p_token)
  for update;

  if not found then
    raise exception 'invite_invalid' using errcode = 'P0001';
  elsif inv.revoked_at is not null then
    raise exception 'invite_revoked' using errcode = 'P0001';
  elsif inv.accepted_at is not null then
    raise exception 'invite_used' using errcode = 'P0001';
  elsif inv.expires_at <= now() then
    raise exception 'invite_expired' using errcode = 'P0001';
  end if;

  select org_id into old_org from public.profiles where id = p_user;

  if old_org is null then
    -- Brand-new user (signup trigger): profile directly in the inviter's organization.
    insert into public.profiles (id, org_id, full_name, role)
    values (p_user, inv.org_id, p_full_name, inv.role);
  elsif old_org = inv.org_id then
    -- Already a colleague: just add the teams (and promote if the invite says admin).
    if inv.role = 'admin' then
      update public.profiles set role = 'admin' where id = p_user;
    end if;
  else
    -- An account from another organization. One user belongs to one organization, so we
    -- only move it when that organization is an empty one-person workspace (signed up
    -- before getting the link). Anything else would lose other people's data.
    if exists (select 1 from public.profiles where org_id = old_org and id <> p_user)
       or exists (select 1 from public.documents where org_id = old_org) then
      raise exception 'invite_other_org' using errcode = 'P0001';
    end if;
    update public.profiles set org_id = inv.org_id, role = inv.role where id = p_user;
    delete from public.organizations where id = old_org;  -- cascades: its teams, memberships, conversations
  end if;

  insert into public.team_members (team_id, user_id)
  select t.id, p_user from public.teams t
  where t.id = any(inv.team_ids) and t.org_id = inv.org_id
  on conflict do nothing;

  -- Every invited team was deleted meanwhile: fall back to General, never "no team".
  if not exists (select 1 from public.team_members tm join public.teams t on t.id = tm.team_id
                 where tm.user_id = p_user and t.org_id = inv.org_id) then
    insert into public.team_members (team_id, user_id)
    select id, p_user from public.teams where org_id = inv.org_id and name = 'General'
    on conflict do nothing;
  end if;

  update public.invites set accepted_by = p_user, accepted_at = now() where id = inv.id;
  return inv.org_id;
end;
$$;

-- For a logged-in user who opens an invite link.
create function public.accept_invite(token text)
returns uuid
language sql
security definer
set search_path = ''
as $$
  select public.join_with_invite(auth.uid(), token, null);
$$;

revoke execute on function public.invite_token_hash(text) from public;
revoke execute on function public.invite_preview(text) from public;
revoke execute on function public.join_with_invite(uuid, text, text) from public, anon, authenticated;
revoke execute on function public.accept_invite(text) from public, anon;
grant execute on function public.invite_token_hash(text) to anon, authenticated;
grant execute on function public.invite_preview(text) to anon, authenticated;
grant execute on function public.accept_invite(text) to authenticated;

-- Signup trigger, new version. With an invite_token in the signup metadata the user joins
-- the inviter's organization; WITHOUT creating an organization of their own. A bad token
-- fails the signup (better than silently creating a wrong, empty company).
create or replace function public.handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  new_org_id  uuid;
  new_team_id uuid;
  invite      text := nullif(trim(new.raw_user_meta_data ->> 'invite_token'), '');
  full_name   text := nullif(trim(new.raw_user_meta_data ->> 'full_name'), '');
begin
  if invite is not null then
    perform public.join_with_invite(new.id, invite, full_name);
    -- The token is used up; don't keep it in the user's metadata (it would end up in JWTs).
    -- Supabase Auth writes the metadata again right after this insert, so the trigger below
    -- (strip_invite_token) removes it on that update too.
    update auth.users set raw_user_meta_data = raw_user_meta_data - 'invite_token' where id = new.id;
    return new;
  end if;

  insert into public.organizations (name)
  values (coalesce(nullif(trim(new.raw_user_meta_data ->> 'company_name'), ''), 'My Company'))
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

create function public.strip_invite_token()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  if new.raw_user_meta_data ? 'invite_token' then
    new.raw_user_meta_data := new.raw_user_meta_data - 'invite_token';
  end if;
  return new;
end;
$$;

revoke execute on function public.strip_invite_token() from public, anon, authenticated;

create trigger on_auth_user_updated_strip_invite
  before update on auth.users
  for each row execute function public.strip_invite_token();

-- -----------------------------------------------------------------------------
-- 5. answer_cache: document scope
-- A question asked about ONE document ("ask about this document") must never be answered
-- from a cache entry made over the whole team, or the other way round. The lookup key
-- (renamed team_scope -> scope) now is "teams:<sorted ids>|docs:<sorted ids or *>".
-- Old keys have the old format and would never match again, so we empty the cache.
-- -----------------------------------------------------------------------------

truncate public.answer_cache;
alter table public.answer_cache rename column team_scope to scope;
alter index public.answer_cache_scope_idx rename to answer_cache_scope_model_idx;
alter table public.answer_cache add column document_ids uuid[] not null default '{}';
comment on column public.answer_cache.document_ids is
  'Documents the question was limited to (empty = the whole team scope). Part of the key via scope.';
