-- The agents that come with loop, for new email and for new pull requests, are agents like those
-- that people make: with a name, an owner and versions. This says which of the two one is.
alter table custom_agents
    add column built_in text check (built_in in ('email', 'pull_requests')),
    -- For the one that LOOP_GITHUB_REPOS sets up: those repositories. It reads them with the
    -- server's own token, so they are not in its versions, which work with a person's access.
    add column settings_watches text[];
-- One for each person's email, and one for the settings. They are brought back, not made twice.
create unique index custom_agents_email on custom_agents (owner)
    where built_in = 'email' and removed_at is null;
create unique index custom_agents_settings on custom_agents (built_in)
    where built_in = 'pull_requests';

-- Whose inbox it is, if that is not its address.
alter table mailboxes add column person text;
update mailboxes m set person = (
    select r.requested_by from emails e join runs r on r.id = e.run_id
    where e.mailbox = m.address order by e.seq desc limit 1);
