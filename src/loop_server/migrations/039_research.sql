-- Whether an agent does without the notes about the person it works for, such as one that searches
-- the web.
alter table custom_agent_versions add column without_notes boolean not null default false;

-- Addresses that connections found, word for word, if an admin set links_to to '*'. Links to these
-- stay in answers.
alter table runs add column found_links text[] not null default '{}';
