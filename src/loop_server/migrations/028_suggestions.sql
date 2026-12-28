-- What loop suggests to someone after it reread their conversations at night. Nothing changes until
-- they approve it. Declined ones stay, so that they are not suggested again.
create table suggestions (
    id         uuid primary key,
    seq        bigint generated always as identity,
    run_id     uuid not null references runs (id),
    call_id    text not null,
    person     text not null,
    kind       text not null check (kind in ('note', 'agent', 'skill', 'knowledge')),
    -- The name of the agent or skill. Empty for a note.
    target     text not null,
    -- What will be saved, and what of it the person sees.
    args       jsonb not null,
    shown      text not null,
    -- What was there when this was suggested. If that changed since, it is not saved.
    version    text not null,
    why        text not null,
    -- The message behind it, and where that is in Slack.
    source     uuid not null references runs (id),
    link       text,
    status     text not null default 'waiting' check (status in
        ('waiting', 'declined', 'expired', 'approved', 'saving', 'saved', 'failed')),
    result     text,
    created_at timestamptz not null default now(),
    decided_at timestamptz,
    -- Its message in Slack, which holds all suggestions of one night, and whether that shows how
    -- things are now.
    send_after timestamptz not null default now(),
    channel    text,
    ts         text,
    is_shown   boolean not null default true,
    unique (run_id, call_id)
);
create index suggestions_person on suggestions (person, seq);
create index suggestions_to_send on suggestions (send_after) where ts is null and status = 'waiting';
create index suggestions_to_save on suggestions (seq) where status in ('approved', 'saving');
create index suggestions_to_show on suggestions (seq) where not is_shown;
