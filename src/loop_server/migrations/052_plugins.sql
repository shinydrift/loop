-- Plugins that an admin uploaded, each as a zip file. Those that come with loop are in its code.
create table plugin_uploads (
    name text primary key,
    data bytea not null,
    added_by text not null,
    added_at timestamptz not null default now()
);

-- Plugins that an admin installed, as they were approved.
create table plugins (
    id uuid primary key,
    name text not null,
    -- A zip file. Without one, it counts as it comes with loop.
    data bytea,
    answers jsonb not null default '{}',
    -- The mail service that people can connect because of it.
    mail text,
    -- What it added here, to know it again: connections, tools, skills and agents. See plugins.py.
    added jsonb not null default '{}',
    installed_by text not null,
    installed_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    removed_at timestamptz
);
create unique index plugins_by_name on plugins (name) where removed_at is null;

-- Whoever connected an inbox before there were plugins goes on as before.
insert into plugins (id, name, mail, installed_by)
select gen_random_uuid(), service, service, 'loop' from (
    select service from sign_ins where service in ('gmail', 'outlook')
    union
    select 'gmail' from mailboxes where person is null
) as there;
