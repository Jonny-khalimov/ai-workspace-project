-- Explicit table permissions for logged-in users (role `authenticated`).
--
-- Two checks must both pass: the GRANT (may this role use the table at all?) and the RLS policy
-- (which rows?). Earlier migrations wrote the policies but relied on Supabase's default grants for
-- these nine tables. The local stack still has those defaults; new cloud projects do not, so in
-- production every query failed with "permission denied for table ...".
--
-- We first remove whatever the defaults gave and then grant exactly what the RLS policies use, so
-- local, CI and production have the same permissions. `anon` gets nothing (see step 11).
-- RULE for new tables: always write the GRANT next to the policies.

revoke all on
  public.organizations, public.profiles, public.teams, public.team_members,
  public.documents, public.chunks, public.conversations, public.messages, public.answer_cache
from authenticated;

grant select, update                 on public.organizations to authenticated;
grant select, insert, update, delete on public.teams         to authenticated;
grant select, insert, delete         on public.team_members  to authenticated;
grant select, insert, update, delete on public.documents     to authenticated;
grant select, insert, update, delete on public.chunks        to authenticated;
grant select, insert, update, delete on public.answer_cache  to authenticated;

-- Updates only on some columns. "revoke all" above also removed these, so they are written again
-- (same columns as before: a user can never change their own role or organization).
grant select on public.profiles to authenticated;
grant update (full_name, answer_language) on public.profiles to authenticated;

grant select, insert, delete on public.conversations to authenticated;
grant update (title, updated_at) on public.conversations to authenticated;

grant select, insert, delete on public.messages to authenticated;
grant update (feedback, feedback_comment) on public.messages to authenticated;
