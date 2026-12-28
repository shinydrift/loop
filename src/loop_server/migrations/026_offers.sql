-- Changes that an admin suggested to the agent for someone else's email. They count once that
-- person agrees, and only the newest one for each agent waits.
create table agent_offers (
    id           uuid primary key,
    agent_id     uuid not null references custom_agents (id),
    offered_by   text not null,
    -- Each is added to what the agent has.
    instructions text not null,
    tools        text[] not null,
    skills       text[] not null,
    created_at   timestamptz not null default now(),
    told         boolean not null default false,
    ended_at     timestamptz,
    agreed       boolean
);
create unique index agent_offers_waiting on agent_offers (agent_id) where ended_at is null;
