-- What agents are meant to achieve, as people set it in the web application.
create table goals (
    id         uuid primary key,
    seq        bigint generated always as identity,
    -- Empty for loop itself.
    agent_id   uuid references custom_agents (id),
    -- What is counted, or "read" if a model reads the agent's answers.
    measure    text not null check (measure in ('failed', 'time', 'cost', 'runs', 'drafts', 'read')),
    -- What should be true of each answer. Only for "read".
    text       text not null default '',
    target     numeric not null,
    made_by    text not null,
    created_at timestamptz not null default now(),
    removed_at timestamptz
);
create index goals_current on goals (agent_id) where removed_at is null;

-- What a model said about each conversation that it read for a goal. The rows are there from the
-- start, so that it can only answer about those.
create table goal_checks (
    run_id     uuid not null references runs (id),
    goal_id    uuid not null references goals (id),
    -- What the two are called in the message to the model.
    goal       int not null,
    number     int not null,
    about      uuid not null references runs (id),
    -- Empty if it did not apply, or if nothing was said yet.
    met        boolean,
    reason     text not null default '',
    primary key (run_id, goal_id, number)
);
create index goal_checks_goal on goal_checks (goal_id);
