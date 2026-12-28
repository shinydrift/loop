-- Spending limits that an admin set by asking loop, in US dollars. The newest row counts, and what
-- it leaves out is as in the server's settings.
create table limit_versions (
    seq        bigint generated always as identity primary key,
    limits     jsonb not null,
    set_by     text not null,
    created_at timestamptz not null default now()
);

-- The model that an admin chose for an agent, or for loop itself, where agent_id is null. The newest
-- row for each counts. Without a model in it, that is the one in the server's settings.
create table model_versions (
    seq        bigint generated always as identity primary key,
    agent_id   uuid references custom_agents (id),
    model      text,
    set_by     text not null,
    created_at timestamptz not null default now()
);
create index model_versions_agent on model_versions (agent_id, seq);
