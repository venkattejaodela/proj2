begin;
create table if not exists public.review_history (
  id uuid primary key,
  owner_id uuid not null references auth.users(id) on delete cascade,
  created_at timestamptz not null default now(),
  job jsonb not null check (job->>'id' = id::text and job->>'status' in ('complete','partial','failed'))
);
create index if not exists review_history_recent on public.review_history(owner_id, created_at desc);
alter table public.review_history enable row level security;
revoke all on public.review_history from anon, authenticated, public;
grant select, insert on public.review_history to authenticated;
drop policy if exists read_own_reviews on public.review_history;
create policy read_own_reviews on public.review_history for select to authenticated
  using ((select auth.uid()) = owner_id);
drop policy if exists insert_own_reviews on public.review_history;
create policy insert_own_reviews on public.review_history for insert to authenticated
  with check ((select auth.uid()) = owner_id);
commit;
