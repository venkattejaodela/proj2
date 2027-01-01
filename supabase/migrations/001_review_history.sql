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
-- The exception block rolls back the probe insert before returning success.
create or replace function public.check_review_history()
returns boolean language plpgsql security invoker set search_path = ''
as $$
declare
  probe uuid := gen_random_uuid();
begin
  begin
    insert into public.review_history(id, owner_id, job)
    values (probe, auth.uid(), jsonb_build_object('id', probe, 'status', 'complete'));
    if not exists (select 1 from public.review_history where id = probe and owner_id = auth.uid()) then
      raise exception 'Probe read failed';
    end if;
    raise sqlstate 'ZX001';
  exception when sqlstate 'ZX001' then
    return not exists (select 1 from public.review_history where id = probe);
  end;
end;
$$;
revoke all on function public.check_review_history() from public, anon;
grant execute on function public.check_review_history() to authenticated;
commit;
