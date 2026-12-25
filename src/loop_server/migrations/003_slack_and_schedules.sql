-- Slack user id of the person a run works for. Empty for runs from the API.
alter table runs add column requested_by text;
alter table actions add column decided_by text;

-- Work the agent booked for later. ended_at is set once it will not run again.
create table schedules (
    id           uuid primary key,
    thread_id    uuid not null references threads (id),
    task         text not null,
    requested_by text,
    cron         text,
    timezone     text not null,
    next_at      timestamptz not null,
    created_at   timestamptz not null default now(),
    ended_at     timestamptz,
    -- The tool call that booked it, so a repeated call books nothing new.
    booking_key  text not null unique
);
create index schedules_due on schedules (next_at) where ended_at is null;

alter table runs add column schedule_id uuid references schedules (id);
create index runs_by_schedule on runs (schedule_id) where finished_at is null;

-- Which Slack conversation a thread belongs to. thread_ts is empty for a whole DM.
create table slack_conversations (
    thread_id uuid primary key references threads (id),
    channel   text not null,
    thread_ts text not null,
    unique (channel, thread_ts)
);

-- When Slack was told about a run's end, and about an action that needs a decision.
alter table runs add column delivered_at timestamptz;
alter table actions add column announced_at timestamptz;
create index runs_undelivered on runs (finished_at)
    where finished_at is not null and delivered_at is null;
create index actions_unannounced on actions (created_at)
    where status = 'pending' and announced_at is null;
