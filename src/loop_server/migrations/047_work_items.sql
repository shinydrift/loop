-- A job that somebody wants done, however many conversations that takes. See work.py.
create table work_items (
    id          uuid primary key,
    -- What people and agents call it.
    number      bigint generated always as identity unique,
    owner       text not null,
    -- The agent that works on it. Empty for loop itself.
    agent_id    uuid references custom_agents (id),
    objective   text not null,
    -- What has to be true before it is done.
    done_when   text[] not null,
    -- The one thing that it is about, such as "order" and "o123", if there is one.
    about_kind  text,
    about_key   text,
    -- The same for requests that mean the same job.
    same_as     text not null,
    state       text not null default 'open' check (state in ('open', 'waiting', 'done', 'dropped')),
    waiting_for text,
    due_at      timestamptz,
    created_at  timestamptz not null default now(),
    changed_at  timestamptz not null default now(),
    closed_at   timestamptz,
    check ((state = 'waiting') = (waiting_for is not null)),
    check ((state in ('done', 'dropped')) = (closed_at is not null))
);
-- One open item for each job, whoever asks at the same moment.
create unique index work_items_open on work_items (owner, agent_id, same_as) nulls not distinct
    where closed_at is null;
create index work_items_owner on work_items (owner, closed_at);

-- What happened, oldest first. Nothing in it is ever changed.
create table work_events (
    id           bigint generated always as identity primary key,
    item_id      uuid not null references work_items (id) on delete cascade,
    at           timestamptz not null default now(),
    kind         text not null
        check (kind in ('opened', 'asked_again', 'noted', 'done', 'dropped', 'reopened')),
    text         text not null default '',
    waiting_for  text,
    -- The run that did it, or the person.
    run_id       uuid references runs (id),
    -- Which call of a tool in that run it was.
    call_id      text,
    person       text,
    -- Whether the run had read what others wrote, which could be in the text.
    outside_text boolean not null default false,
    check (run_id is not null or person is not null),
    -- A call that is repeated after a crash counts once.
    unique (run_id, call_id)
);
create index work_events_item on work_events (item_id, id);
