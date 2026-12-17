-- =============================================================================
-- Feature 5: career assistant.
--   1. career_events: counts for the public page (nothing about visitors or their documents)
--   2. profiles.can_hire: the "hiring" permission, granted by an admin
--   3. job_openings, applicants, applicant_identities, applicant_jobs
--   4. hiring_audit_log: who uploaded, viewed, revealed, re-scored, exported or deleted whom
--   5. retention: applicants are deleted N days after their opening was closed
--   6. activity: applicants_processed / applicants_failed, for the person who uploaded
--
-- What is NOT here: the original files, birth dates, sex, marital status, family, hometown, religion
-- and so on. The API removes them before anything is stored. There is no column for them.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. Public page
-- -----------------------------------------------------------------------------

create table public.career_events (
  id          bigint generated always as identity primary key,
  kind        text not null check (kind in (
                'analysis', 'question', 'export', 'rate_limited', 'turnstile_failed', 'injection_flagged')),
  name        text not null default '' check (name ~ '^[a-z0-9_]{0,40}$'),
  status      text not null default 'ok' check (status in ('ok', 'error', 'quota')),
  latency_ms  integer check (latency_ms >= 0),
  created_at  timestamptz not null default now()
);
create index career_events_created_at_idx on public.career_events (created_at);
alter table public.career_events enable row level security;  -- and no policy: backend only
revoke all on public.career_events from public, anon, authenticated, service_role;
grant insert, select, delete on public.career_events to service_role;

-- -----------------------------------------------------------------------------
-- 2. The hiring permission. No column grant: only the function below can change it.
-- -----------------------------------------------------------------------------

alter table public.profiles add column can_hire boolean not null default false;

create function public.can_hire()
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (select 1 from public.profiles where id = auth.uid() and (role = 'admin' or can_hire));
$$;
revoke execute on function public.can_hire() from public, anon;
grant execute on function public.can_hire() to authenticated;

create function public.set_hiring_permission(target_user uuid, allowed boolean)
returns void
language plpgsql
security definer
set search_path = ''
as $$
begin
  if not public.is_org_admin() then
    raise exception 'not_admin' using errcode = '42501';
  end if;
  update public.profiles set can_hire = allowed where id = target_user and org_id = public.current_org_id();
  if not found then
    raise exception 'member_not_found' using errcode = 'P0002';
  end if;
end;
$$;
revoke execute on function public.set_hiring_permission(uuid, boolean) from public, anon;
grant execute on function public.set_hiring_permission(uuid, boolean) to authenticated;

-- The member list also shows the permission. A return type can't be altered: drop + create.
drop function public.org_members();
create function public.org_members()
returns table (user_id uuid, full_name text, email text, role text, created_at timestamptz, team_ids uuid[], can_hire boolean)
language sql
stable
security definer
set search_path = ''
as $$
  select p.id, p.full_name, u.email::text, p.role, p.created_at,
         coalesce(array_agg(tm.team_id) filter (where tm.team_id is not null), '{}'), p.can_hire
  from public.profiles p
  join auth.users u on u.id = p.id
  left join public.team_members tm on tm.user_id = p.id
  where p.org_id = public.current_org_id() and public.is_org_admin()
  group by p.id, u.email
  order by p.created_at;
$$;
revoke execute on function public.org_members() from public, anon;
grant execute on function public.org_members() to authenticated;

-- -----------------------------------------------------------------------------
-- 3. Openings and applicants
-- -----------------------------------------------------------------------------

create table public.job_openings (
  id                uuid primary key default gen_random_uuid(),
  org_id            uuid not null references public.organizations (id) on delete cascade,
  title             text not null check (char_length(title) between 1 and 200),
  description       text not null default '' check (char_length(description) <= 20000),
  criteria          jsonb not null default '[]'::jsonb check (jsonb_typeof(criteria) = 'array'),  -- core.career.schemas.Requirement
  min_years         integer check (min_years between 1 and 40),
  education         text not null default 'none'
                      check (education in ('none', 'highschool', 'associate', 'bachelor', 'master', 'doctor')),
  portfolio_weight  double precision not null default 0 check (portfolio_weight between 0 and 0.5),  -- 0 = not part of the score
  status            text not null default 'open' check (status in ('open', 'closed')),
  closed_at         timestamptz,  -- set by a trigger; the retention period starts here
  criteria_changed_at timestamptz not null default now(),  -- a score older than this is out of date
  applicant_counter integer not null default 0,
  created_by        uuid references public.profiles (id) on delete set null,
  created_at        timestamptz not null default now(),
  updated_at        timestamptz not null default now()
);
create index job_openings_org_idx on public.job_openings (org_id, created_at desc);

create trigger job_openings_set_updated_at before update on public.job_openings
  for each row execute function public.set_updated_at();

create function public.stamp_opening_changes()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  if new.status = 'closed' and old.status = 'open' then
    new.closed_at := now();
  elsif new.status = 'open' then
    new.closed_at := null;
  end if;
  if (new.criteria, new.min_years, new.education, new.portfolio_weight)
     is distinct from (old.criteria, old.min_years, old.education, old.portfolio_weight) then
    new.criteria_changed_at := now();
  end if;
  return new;
end;
$$;
revoke execute on function public.stamp_opening_changes() from public, anon, authenticated;
create trigger job_openings_stamp_changes before update on public.job_openings
  for each row execute function public.stamp_opening_changes();

alter table public.job_openings enable row level security;
create policy "hiring users see their organization's openings"
  on public.job_openings for select to authenticated
  using (org_id = (select public.current_org_id()) and (select public.can_hire()));
create policy "hiring users create openings as themselves"
  on public.job_openings for insert to authenticated
  with check (org_id = (select public.current_org_id()) and (select public.can_hire()) and created_by = (select auth.uid()));
create policy "hiring users edit their organization's openings"
  on public.job_openings for update to authenticated
  using (org_id = (select public.current_org_id()) and (select public.can_hire()))
  with check (org_id = (select public.current_org_id()) and (select public.can_hire()));
create policy "hiring users delete their organization's openings"
  on public.job_openings for delete to authenticated
  using (org_id = (select public.current_org_id()) and (select public.can_hire()));
revoke all on public.job_openings from public, anon, authenticated;
grant select, delete on public.job_openings to authenticated;
grant insert (org_id, title, description, criteria, min_years, education, portfolio_weight, created_by)
  on public.job_openings to authenticated;
grant update (title, description, criteria, min_years, education, portfolio_weight, status)
  on public.job_openings to authenticated;

-- One applicant. Everything here is already BLINDED: no name, no contact, no protected attribute.
create table public.applicants (
  id                   uuid primary key default gen_random_uuid(),
  org_id               uuid not null references public.organizations (id) on delete cascade,
  opening_id           uuid not null references public.job_openings (id) on delete cascade,
  number               integer not null check (number >= 1),  -- shown as "지원자 3"
  status               text not null default 'processing' check (status in ('processing', 'ready', 'failed')),
  error_code           text check (char_length(error_code) <= 40),
  -- From fixed rules (core/career/matching.py), there from the first second.
  match                jsonb not null,
  total                double precision not null check (total between 0 and 100),
  scored_at            timestamptz not null default now(),
  -- What the resume says and what the AI wrote about it. Not readable directly: see open_applicant().
  lines                jsonb not null,
  removed              jsonb not null default '[]'::jsonb,
  profile              jsonb,
  portfolio            jsonb,
  summary              jsonb,
  questions            jsonb,
  has_links            boolean not null default false,
  injection_flagged    boolean not null default false,
  consent_confirmed_by uuid references public.profiles (id) on delete set null,
  consent_confirmed_at timestamptz not null default now(),
  created_by           uuid references public.profiles (id) on delete set null,
  created_at           timestamptz not null default now(),
  unique (opening_id, number)
);
create index applicants_ranking_idx on public.applicants (opening_id, total desc);

alter table public.applicants enable row level security;
create policy "hiring users see their organization's applicants"
  on public.applicants for select to authenticated
  using (org_id = (select public.current_org_id()) and (select public.can_hire()));
create policy "hiring users delete their organization's applicants"
  on public.applicants for delete to authenticated
  using (org_id = (select public.current_org_id()) and (select public.can_hire()));
revoke all on public.applicants from public, anon, authenticated;
-- The ranking needs these columns. The resume, the summary and the questions are missing on purpose.
grant select (id, org_id, opening_id, number, status, error_code, match, total, scored_at, has_links, injection_flagged,
              created_by, created_at) on public.applicants to authenticated;
grant delete on public.applicants to authenticated;

-- Who the applicant is. A table of its own, so that no query for a ranking can return it by accident.
-- RLS on and no policy: only reveal_applicant() reads it, and that writes the audit log.
create table public.applicant_identities (
  applicant_id  uuid primary key references public.applicants (id) on delete cascade,
  full_name     text check (char_length(full_name) <= 100),
  emails        text[] not null default '{}',
  phones        text[] not null default '{}',
  links         text[] not null default '{}'
);
alter table public.applicant_identities enable row level security;
revoke all on public.applicant_identities from public, anon, authenticated;

-- The queue of the background worker (like meeting_jobs). Backend only.
create table public.applicant_jobs (
  applicant_id  uuid primary key references public.applicants (id) on delete cascade,
  batch_id      uuid not null,  -- one upload: one notification
  user_id       uuid references public.profiles (id) on delete set null,
  attempts      integer not null default 0 check (attempts >= 0),
  run_after     timestamptz not null default now(),
  claimed_at    timestamptz
);
create index applicant_jobs_due_idx on public.applicant_jobs (run_after);
create index applicant_jobs_batch_idx on public.applicant_jobs (batch_id);
alter table public.applicant_jobs enable row level security;
revoke all on public.applicant_jobs from public, anon, authenticated;

-- -----------------------------------------------------------------------------
-- 4. Audit log. It has no foreign key to the applicant: the entry stays when the applicant is deleted,
-- and it never holds a name, only "applicant 3 of opening X".
-- -----------------------------------------------------------------------------

create table public.hiring_audit_log (
  id                bigint generated always as identity primary key,
  org_id            uuid not null references public.organizations (id) on delete cascade,
  actor_id          uuid references public.profiles (id) on delete set null,  -- null = the system (retention)
  action            text not null check (action in (
                      'uploaded', 'viewed', 'revealed', 'rescored', 'exported', 'deleted',
                      'opening_created', 'criteria_changed', 'opening_closed', 'opening_reopened', 'opening_deleted')),
  opening_id        uuid,
  opening_title     text,
  applicant_id      uuid,
  applicant_number  integer,
  created_at        timestamptz not null default now()
);
create index hiring_audit_log_org_idx on public.hiring_audit_log (org_id, created_at desc);
alter table public.hiring_audit_log enable row level security;
create policy "admins read their organization's hiring log"
  on public.hiring_audit_log for select to authenticated
  using (org_id = (select public.current_org_id()) and (select public.is_org_admin()));
revoke all on public.hiring_audit_log from public, anon, authenticated;
grant select on public.hiring_audit_log to authenticated;  -- nobody can write, change or delete an entry

create function public.log_applicant(p_applicant uuid, p_action text, p_actor uuid)
returns void
language sql
security definer
set search_path = ''
as $$
  insert into public.hiring_audit_log (org_id, actor_id, action, opening_id, opening_title, applicant_id, applicant_number)
  select a.org_id, p_actor, p_action, a.opening_id, o.title, a.id, a.number
  from public.applicants a join public.job_openings o on o.id = a.opening_id where a.id = p_applicant;
$$;
revoke execute on function public.log_applicant(uuid, text, uuid) from public, anon, authenticated;

-- Triggers write what a program could forget to write.
create function public.audit_applicants()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if tg_op = 'INSERT' then
    perform public.log_applicant(new.id, 'uploaded', new.created_by);
    return new;
  end if;
  -- The whole organization is being deleted: its log goes too.
  if exists (select 1 from public.organizations where id = old.org_id) then
    insert into public.hiring_audit_log (org_id, actor_id, action, opening_id, opening_title, applicant_id, applicant_number)
    values (old.org_id, (select id from public.profiles where id = auth.uid()), 'deleted', old.opening_id,
            (select title from public.job_openings where id = old.opening_id), old.id, old.number);
  end if;
  return old;
end;
$$;
revoke execute on function public.audit_applicants() from public, anon, authenticated;
create trigger applicants_audit after insert or delete on public.applicants
  for each row execute function public.audit_applicants();

create function public.audit_openings()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  row_ public.job_openings := case when tg_op = 'DELETE' then old else new end;
  what text := case
    when tg_op = 'INSERT' then 'opening_created'
    when tg_op = 'DELETE' then 'opening_deleted'
    when new.status <> old.status then case new.status when 'closed' then 'opening_closed' else 'opening_reopened' end
    when (new.criteria, new.min_years, new.education, new.portfolio_weight)
         is distinct from (old.criteria, old.min_years, old.education, old.portfolio_weight) then 'criteria_changed'
  end;
begin
  if what is not null and exists (select 1 from public.organizations where id = row_.org_id) then
    insert into public.hiring_audit_log (org_id, actor_id, action, opening_id, opening_title)
    values (row_.org_id, (select id from public.profiles where id = auth.uid()), what, row_.id, row_.title);
  end if;
  return row_;
end;
$$;
revoke execute on function public.audit_openings() from public, anon, authenticated;
create trigger job_openings_audit after insert or update or delete on public.job_openings
  for each row execute function public.audit_openings();

-- Opening an applicant = reading the details AND writing the log. There is no other way to read them.
create function public.open_applicant(p_id uuid)
returns setof public.applicants
language plpgsql
security definer
set search_path = ''
as $$
begin
  if public.can_hire() and exists (select 1 from public.applicants where id = p_id and org_id = public.current_org_id()) then
    perform public.log_applicant(p_id, 'viewed', auth.uid());
    return query select * from public.applicants where id = p_id;
  end if;
end;
$$;

-- The name and the contact data, for inviting somebody to an interview.
create function public.reveal_applicant(p_id uuid)
returns table (full_name text, emails text[], phones text[], links text[])
language plpgsql
security definer
set search_path = ''
as $$
begin
  if public.can_hire() and exists (select 1 from public.applicants where id = p_id and org_id = public.current_org_id()) then
    perform public.log_applicant(p_id, 'revealed', auth.uid());
    return query select i.full_name, i.emails, i.phones, i.links from public.applicant_identities i where i.applicant_id = p_id;
  end if;
end;
$$;
revoke execute on function public.open_applicant(uuid) from public, anon;
revoke execute on function public.reveal_applicant(uuid) from public, anon;
grant execute on function public.open_applicant(uuid) to authenticated;
grant execute on function public.reveal_applicant(uuid) to authenticated;

-- -----------------------------------------------------------------------------
-- 5. Retention. 채용절차법 시행령 제4조: applicants may ask for their documents for 14 to 180 days after the
-- decision; 법 제11조 제4항 and 개인정보 보호법 제21조: destroy them afterwards. The delete trigger writes the log.
-- -----------------------------------------------------------------------------

create function public.purge_expired_applicants(p_days integer, p_org uuid default null)
returns integer
language plpgsql
security definer
set search_path = ''
as $$
declare
  n integer;
begin
  if p_days not between 14 and 180 then
    raise exception 'invalid_retention' using errcode = '22023';
  end if;
  delete from public.applicants a using public.job_openings o
  where o.id = a.opening_id and o.status = 'closed' and o.closed_at < now() - make_interval(days => p_days)
    and (p_org is null or a.org_id = p_org);
  get diagnostics n = row_count;
  return n;
end;
$$;
revoke execute on function public.purge_expired_applicants(integer, uuid) from public, anon, authenticated;

-- -----------------------------------------------------------------------------
-- 6. Activity: the uploader hears when a batch is done.
-- -----------------------------------------------------------------------------

alter table public.activity_events
  add column opening_id uuid references public.job_openings (id) on delete cascade,
  drop constraint activity_events_type_check,
  add constraint activity_events_type_check check (type in (
    'member_signed_up', 'member_logged_in', 'member_logged_out', 'member_deleted_profile',
    'signup_failed', 'login_failed', 'key_emailed', 'key_email_failed', 'key_revoked',
    'meeting_processed', 'meeting_failed', 'applicants_processed', 'applicants_failed')),
  alter column failed set expression as
    (type in ('signup_failed', 'login_failed', 'key_email_failed', 'meeting_failed', 'applicants_failed'));

drop policy "admins see the organization's activity, creators their own meetings" on public.activity_events;
create policy "admins see the organization's activity, everyone their own work"
  on public.activity_events for select to authenticated
  using (
    org_id = (select public.current_org_id())
    and case when type in ('meeting_processed', 'meeting_failed', 'applicants_processed', 'applicants_failed')
             then user_id = (select auth.uid())
             else (select public.is_org_admin()) end
  );
