-- A goal is one sentence now, that any number of agents can have. What was counted until now is not a
-- goal any more, but a limit on the health page.
create table agent_goals (
    goal_id  uuid not null references goals (id),
    -- Empty for loop itself.
    agent_id uuid references custom_agents (id),
    -- Whose share of the daily limit pays for reading this agent's answers.
    added_by text not null,
    added_at timestamptz not null default now(),
    unique nulls not distinct (goal_id, agent_id)
);
insert into agent_goals (goal_id, agent_id, added_by, added_at)
    select id, agent_id, made_by, created_at from goals
    where measure = 'read' and removed_at is null;

create table health_limits (
    id       uuid primary key,
    seq      bigint generated always as identity,
    -- Empty for loop itself.
    agent_id uuid references custom_agents (id),
    measure  text not null
        check (measure in ('failed', 'time', 'cost', 'runs', 'drafts', 'by')),
    target   numeric not null,
    set_by   text not null,
    set_at   timestamptz not null default now(),
    unique nulls not distinct (agent_id, measure)
);
insert into health_limits (id, agent_id, measure, target, set_by, set_at)
    select id, agent_id, measure, target, made_by, created_at from goals
    where measure <> 'read' and removed_at is null order by seq;
delete from goals where measure <> 'read';

-- Whose answers were read, as several agents can have the same goal.
alter table goal_checks add column agent_id uuid references custom_agents (id);
update goal_checks c set agent_id = g.agent_id from goals g where g.id = c.goal_id;

alter table goals
    drop column agent_id,
    drop column measure,
    drop column target,
    -- What was read before says nothing about the new words.
    add column changed_at timestamptz;

-- The goals of the agent as they were when the run was asked for: the id and the text of each.
alter table eval_runs add column goals jsonb not null default '[]';
