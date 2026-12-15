-- Feature 3: an action item like "제가 하겠습니다" gets its owner from the speaker label ("화자 2"),
-- and speaker recognition makes mistakes. Such an owner is a guess until a person confirms it.
alter table public.action_items add column owner_confirmed boolean not null default true;
