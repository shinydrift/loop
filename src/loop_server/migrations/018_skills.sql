-- The skills that an agent can open, by name. Their text is in a folder on the server.
alter table custom_agent_versions add column skills text[] not null default '{}';
