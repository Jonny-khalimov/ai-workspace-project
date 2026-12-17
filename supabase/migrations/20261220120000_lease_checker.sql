-- Feature 4: the public lease checker.
--
-- Contracts are never stored. This table only counts WHAT happened (an analysis, a question, a
-- call to a public API, a refused bot), so the operator can see the use of the free quotas. There is
-- no column for a user, an IP address, an address or any text, so content cannot end up here by mistake.

create table public.lease_events (
  id          bigint generated always as identity primary key,
  kind        text not null check (kind in (
                'analysis', 'check', 'question', 'export', 'data_api',
                'rate_limited', 'turnstile_failed', 'injection_flagged')),
  -- A fixed name from our code: the API ("molit_villa"), the limit ("lease_ip_day"), the format ("pdf").
  name        text not null default '' check (name ~ '^[a-z0-9_]{0,40}$'),
  status      text not null default 'ok' check (status in ('ok', 'error', 'quota')),
  latency_ms  integer check (latency_ms >= 0),
  created_at  timestamptz not null default now()
);
create index lease_events_created_at_idx on public.lease_events (created_at);

-- RLS on and no policies: nobody reads or writes it through the Supabase API. The backend role
-- (service_role) inserts; admins get daily totals from the function below.
alter table public.lease_events enable row level security;
revoke all on public.lease_events from anon, authenticated;
revoke all on public.lease_events from service_role;
grant insert, select, delete on public.lease_events to service_role;

-- Daily totals for the admin dashboard. The page is public, so the numbers belong to no
-- organization: every organization admin may see them, and nothing smaller than a day and a kind.
create function public.lease_usage(p_from timestamptz, p_to timestamptz, p_tz text default 'Asia/Seoul')
returns table (day date, kind text, name text, status text, events bigint, avg_latency_ms integer)
language plpgsql
stable
security definer
set search_path = ''
as $$
begin
  if not public.is_org_admin() then
    raise exception 'admin only' using errcode = '42501';
  end if;
  return query
    select (e.created_at at time zone p_tz)::date, e.kind, e.name, e.status, count(*),
           avg(e.latency_ms)::integer
    from public.lease_events e
    where e.created_at >= p_from and e.created_at < p_to
    group by 1, 2, 3, 4
    order by 1, 2, 3, 4;
end;
$$;
revoke execute on function public.lease_usage(timestamptz, timestamptz, text) from public, anon, authenticated;
grant execute on function public.lease_usage(timestamptz, timestamptz, text) to authenticated;

-- Security log: refused bots.
alter table public.security_events drop constraint security_events_type_check;
alter table public.security_events add constraint security_events_type_check check (type in (
  'canary_leak', 'blocked_recipient', 'injection_flagged', 'injection_action',
  'rate_limited', 'worker_key_failed', 'login_failed', 'account_deleted', 'organization_deleted',
  'retention_purge', 'turnstile_failed'));
