-- What an agent looks like on the pages, by the names in looks.py. It is no part of what the agent
-- does, so it needs no new version. Null until somebody chooses.
alter table custom_agents add column icon text, add column color text;
