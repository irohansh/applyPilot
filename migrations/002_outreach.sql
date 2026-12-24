-- ApplyPilot: referral outreach (email templates + sent mails).
-- Paste into the Supabase SQL Editor and run once, after 001. Safe to re-run.

begin;

create table if not exists public.email_templates (
    id         uuid primary key,
    name       text not null check (length(name) between 1 and 200),
    subject    text not null default '' check (length(subject) <= 300 and subject !~ '[\r\n]'),
    body       text not null default '' check (length(body) <= 20000),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create table if not exists public.outreach (
    id               uuid primary key,
    application_id   uuid references public.applications (id) on delete set null,
    email            text not null check (length(email) between 3 and 320),
    name             text not null default '' check (length(name) <= 200),
    subject          text not null check (length(subject) <= 300 and subject !~ '[\r\n]'),
    body             text not null check (length(body) <= 20000),
    resume           text not null default '' check (length(resume) <= 300),
    status           text not null default 'queued'
                     check (status in ('queued', 'sent', 'failed', 'replied', 'cancelled')),
    error            text not null default '' check (length(error) <= 1000),
    gmail_message_id text not null default '' check (length(gmail_message_id) <= 200),
    sent_at          timestamptz,
    replied_at       timestamptz,
    created_at       timestamptz not null default now(),
    updated_at       timestamptz not null default now()
);

create index if not exists outreach_email_idx       on public.outreach (lower(email));
create index if not exists outreach_application_idx on public.outreach (application_id);
create index if not exists outreach_sent_at_idx     on public.outreach (sent_at) where sent_at is not null;
create index if not exists outreach_status_idx      on public.outreach (status);

-- updated_at maintained by the database (reuses the trigger function from 001)
drop trigger if exists email_templates_set_updated_at on public.email_templates;
create trigger email_templates_set_updated_at
    before update on public.email_templates
    for each row execute function public.applications_set_updated_at();
drop trigger if exists outreach_set_updated_at on public.outreach;
create trigger outreach_set_updated_at
    before update on public.outreach
    for each row execute function public.applications_set_updated_at();

-- Same lock-down as applications: RLS on, no policies, backend (secret key) only.
alter table public.email_templates enable row level security;
alter table public.outreach        enable row level security;
revoke all on table public.email_templates, public.outreach from public, anon, authenticated;
grant select, insert, update, delete on table public.email_templates, public.outreach to service_role;

commit;

notify pgrst, 'reload schema';
