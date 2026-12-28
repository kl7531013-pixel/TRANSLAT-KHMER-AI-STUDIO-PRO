-- Run this once in Supabase SQL Editor.
-- The private bucket keeps uploaded videos and translated outputs non-public.
create table if not exists public.jobs (
  id text primary key,
  data jsonb not null,
  updated_at timestamptz not null default now()
);

create or replace function public.set_jobs_updated_at()
returns trigger
language plpgsql
as $$
begin
  new.updated_at = now();
  return new;
end;
$$;

drop trigger if exists jobs_updated_at on public.jobs;
create trigger jobs_updated_at
before update on public.jobs
for each row execute function public.set_jobs_updated_at();

alter table public.jobs enable row level security;

insert into storage.buckets (id, name, public, file_size_limit)
values ('translat-media', 'translat-media', false, 536870912)
on conflict (id) do update set public = false, file_size_limit = 536870912;
