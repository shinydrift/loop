-- Agents that summarise the new pull requests of these repositories, with the GitHub access of
-- the person who saved them.
alter table custom_agent_versions add column watches text[] not null default '{}';
-- Why such an agent cannot do its job now, and whether its channel was told.
alter table custom_agents add column trouble text, add column trouble_told boolean not null
    default true;

-- Several agents can watch one repository. No agent means the one from the settings.
alter table pull_requests
    drop constraint pull_requests_repository_fkey,
    drop constraint pull_requests_repository_number_key,
    add column agent_id uuid references custom_agents (id),
    add unique nulls not distinct (repository, number, agent_id);
alter table repositories
    drop constraint repositories_pkey,
    add column agent_id uuid references custom_agents (id),
    add unique nulls not distinct (name, agent_id);
