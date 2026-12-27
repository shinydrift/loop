-- Whom an agent runs as when it runs by itself. Null means whoever saved that version. Anyone else
-- has to agree first, to exactly that version.
alter table custom_agent_versions add column runs_as text,
    add column runs_as_agreed boolean not null default false;
-- Whether that person was told that they are asked.
alter table custom_agents add column runner_asked boolean not null default true;

-- private_to is now about the current part of a conversation. When someone else goes on with it, a
-- new part begins, with the messages and answers but not with what the agent looked up. So
-- threads.others_wrote has no use any more. It stays for going back to an older version.
alter table threads
    -- The part that began with "new conversation". Nothing from before it may come back.
    add column began_part int not null default 0,
    -- Whether the current part goes on with the files that the agent wrote in the one before.
    add column carries_files boolean not null default true;
update threads set began_part = part;
