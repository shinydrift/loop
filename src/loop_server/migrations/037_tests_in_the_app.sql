-- Tests that people write in the web application. Those of loop itself are files in evals/. One that
-- is changed or removed there gets a row here, which then counts in place of the file.
create table eval_cases (
    id         uuid primary key,
    -- Without one, it is a test of loop itself.
    agent_id   uuid references custom_agents (id),
    name       text not null,
    -- As in the files. Null once somebody removed it.
    body       jsonb,
    changed_by text not null,
    changed_at timestamptz not null default now(),
    unique nulls not distinct (agent_id, name)
);

-- Until now, a run was only kept once it was over. Now one can wait for its turn, and be stopped.
alter table eval_runs
    alter column finished_at drop not null,
    alter column finished_at drop default,
    alter column cost_usd set default 0,
    alter column started_at drop not null,
    add column status text not null default 'done'
        check (status in ('waiting', 'running', 'done', 'stopped', 'failed')),
    add column asked_at timestamptz not null default now(),
    -- Null for one from the command line.
    add column asked_by text,
    add column agent_id uuid references custom_agents (id),
    -- The tests as they were when it was asked for, by name.
    add column cases jsonb not null default '{}',
    -- A change that is compared with the agent as it is: the form that saves it, and what it means.
    add column candidate jsonb,
    add column stop_asked boolean not null default false,
    -- Why it failed.
    add column problem text;
create index on eval_runs (seq) where status in ('waiting', 'running');

alter table eval_results
    add column side text not null default 'now' check (side in ('now', 'changed'));

-- Whether people agree with what the judge said about one goal.
create table eval_ratings (
    run_id   uuid not null,
    place    int not null,
    goal     int not null,
    person   text not null,
    agrees   boolean not null,
    rated_at timestamptz not null default now(),
    primary key (run_id, place, goal, person),
    foreign key (run_id, place) references eval_results (run_id, place) on delete cascade
);

-- Answers that somebody was not happy with, until they are dealt with.
create table bad_answers (
    id         uuid primary key,
    run_id     uuid not null references runs (id) on delete cascade,
    marked_by  text not null,
    note       text not null,
    marked_at  timestamptz not null default now(),
    settled_at timestamptz,
    unique (run_id, marked_by)
);
