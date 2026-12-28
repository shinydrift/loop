-- What a person ran into with something shared that they cannot change themselves, noted while loop
-- reread their conversations. Admins get suggestions from it, and never the conversation itself.
create table findings (
    id         uuid primary key,
    seq        bigint generated always as identity,
    run_id     uuid not null references runs (id),
    call_id    text not null,
    -- The name of an agent or skill. Empty for loop itself.
    about      text not null,
    text       text not null,
    created_at timestamptz not null default now(),
    unique (run_id, call_id)
);
create index findings_recent on findings (created_at);

-- Empty for a suggestion that comes from findings, as an admin gets no conversation of others.
alter table suggestions alter column source drop not null;
-- Now also for what admins want from loop itself.
alter table suggestions drop constraint suggestions_kind_check;
alter table suggestions add constraint suggestions_kind_check
    check (kind in ('note', 'agent', 'skill', 'knowledge', 'loop'));
