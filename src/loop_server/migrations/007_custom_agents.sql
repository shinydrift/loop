-- What people may do. Someone who is not here is a member.
create table roles (
    user_id    text primary key,
    role       text not null check (role in ('admin', 'builder')),
    given_by   text not null,
    created_at timestamptz not null default now()
);

-- Agents that people made by talking to loop.
create table custom_agents (
    id         uuid primary key,
    name       text not null,
    -- Slack user id of the person who made it. Scheduled runs work for this person.
    owner      text not null,
    created_at timestamptz not null default now(),
    removed_at timestamptz,
    -- The next scheduled run, and the Slack channel its answer goes to.
    next_at    timestamptz,
    channel    text
);
create unique index custom_agents_name on custom_agents (name) where removed_at is null;
create index custom_agents_due on custom_agents (next_at)
    where next_at is not null and removed_at is null;

-- Every version is kept, so that a run ends with the one it began with.
create table custom_agent_versions (
    id           uuid primary key,
    seq          bigint generated always as identity,
    agent_id     uuid not null references custom_agents (id),
    instructions text not null,
    tools        text[] not null,
    cron         text,
    timezone     text not null,
    saved_by     text not null,
    created_at   timestamptz not null default now()
);
create index custom_agent_versions_by_agent on custom_agent_versions (agent_id, seq);

-- A Slack channel in which the answer starts a new conversation.
alter table runs add column post_to text;
