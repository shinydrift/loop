-- What "loop-server eval" found, for the web application. Until now it was only printed.
create table eval_runs (
    id             uuid primary key,
    seq            bigint generated always as identity,
    model          text not null,
    judge          text not null,
    -- Who played the people. Null without a conversation among the cases.
    person         text,
    cost_usd       numeric not null,
    started_at     timestamptz not null,
    finished_at    timestamptz not null default now()
);

create table eval_results (
    run_id     uuid not null references eval_runs (id) on delete cascade,
    -- A case comes more than once if it was repeated.
    place      int not null,
    name       text not null,
    agent      text not null,
    -- Void says nothing about the agent.
    outcome    text not null check (outcome in ('passed', 'failed', 'void')),
    problems   jsonb not null,
    -- For each requirement of a conversation: what it is, whether it was met, and why.
    verdicts   jsonb not null,
    -- What the agent answered.
    answer     text not null,
    primary key (run_id, place)
);
