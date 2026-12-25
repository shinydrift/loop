alter table runs drop constraint runs_status_check;
alter table runs add constraint runs_status_check
    check (status in ('queued', 'running', 'waiting', 'succeeded', 'failed', 'stopped'));
alter table runs add column stop_requested boolean not null default false;

drop index runs_unfinished;
create index runs_unfinished on runs (thread_id, seq) where finished_at is null;

-- Tool calls that need a person's yes. The row is also what stops one from running twice.
create table actions (
    id           uuid primary key,
    run_id       uuid not null references runs (id),
    tool_call_id text not null,
    tool         text not null,
    args         json not null,
    status       text not null default 'pending'
                 check (status in ('pending', 'approved', 'rejected', 'executing',
                                   'done', 'failed', 'cancelled')),
    note         text,
    result       text,
    created_at   timestamptz not null default now(),
    decided_at   timestamptz,
    unique (run_id, tool_call_id)
);

-- The run log. Model calls carry their cost, which the spend caps add up.
create table run_events (
    id         bigint generated always as identity primary key,
    run_id     uuid not null references runs (id),
    created_at timestamptz not null default now(),
    kind       text not null,
    detail     json not null,
    cost_usd   numeric
);
create index run_events_by_run on run_events (run_id, id);
create index run_events_cost on run_events (created_at) where cost_usd is not null;
