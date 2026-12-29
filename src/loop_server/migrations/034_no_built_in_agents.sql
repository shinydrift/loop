-- No agent comes with loop any more. A new email or a new pull request can start any agent, and an
-- agent for either has all of its instructions itself. Those that did come with loop become such
-- agents here, and keep their versions, runs and drafts.
--
-- An earlier version goes by custom_agents.built_in and settings_watches, so they stay as they are.
-- Nothing else reads them now.

-- Whether each new email to the owner starts it.
alter table custom_agent_versions add column watches_inbox boolean not null default false;

update custom_agent_versions v
set watches_inbox = true,
    instructions = concat_ws(E'\n\nWhere this differs from the above, this counts:\n', $job$Write a draft reply to each email that needs a reply from me. Leave out those that need none, such as a receipt, an announcement, or thanks that ends a conversation.

- Answer in the language of the email.
- Answer every question asked, in the order asked, and stop there. Keep it short.
- Match how formal the sender is, and how I wrote earlier in the conversation.$job$,
                             nullif(btrim(v.instructions), ''))
from custom_agents a
where a.id = v.agent_id and a.built_in = 'email';

update custom_agent_versions v
set instructions = concat_ws(E'\n\nWhere this differs from the above, this counts:\n', $job$Tell the team what each new pull request changes, in at most 120 words.

- Begin with one or two sentences on what changes for the people who use or run this software.
- Then up to four short bullets on what a reviewer should look at first, naming the file. Pick what could break, lose data, open a security hole or cost money. Leave this out for a trivial change.
- Say so if the description claims something that the code does not show.
- Do not praise.$job$,
                             nullif(btrim(v.instructions), ''))
from custom_agents a
where a.id = v.agent_id and (a.built_in = 'pull_requests' or v.watches <> '{}');

-- The one from the settings read GitHub with a token of the server, and posted in a channel from the
-- settings. Now it works like the others: as the admin who saved it last, or the only one there is,
-- and in the channel of its last summary.
update custom_agents a
set owner = coalesce(
        (select r.person from custom_agent_versions v
                         join roles r on r.person = v.saved_by and r.role = 'admin'
         where v.agent_id = a.id order by v.seq desc limit 1),
        (select min(person) from roles where role = 'admin' having count(*) = 1),
        a.owner),
    channel = (select c.channel from pull_requests p
                                join runs r on r.id = p.run_id
                                join slack_conversations c on c.thread_id = r.thread_id
               where p.agent_id is null and p.posted_at is not null
               order by p.posted_at desc limit 1)
where a.built_in = 'pull_requests';
-- Without anyone to work for, or a place for its answers, somebody has to set up another.
update custom_agents set removed_at = now()
where built_in = 'pull_requests' and removed_at is null and (owner = 'settings' or channel is null);

update custom_agent_versions v
set watches = coalesce(a.settings_watches, '{}'),
    saved_by = case when v.saved_by = 'settings' then a.owner else v.saved_by end
from custom_agents a
where a.id = v.agent_id and a.built_in = 'pull_requests';

-- What it did and how far it has read, so that it misses and repeats nothing.
update repositories set agent_id = a.id
from custom_agents a where a.built_in = 'pull_requests' and agent_id is null;
update pull_requests set agent_id = a.id
from custom_agents a where a.built_in = 'pull_requests' and agent_id is null;
-- Slack threads from before it had versions.
update slack_conversations c set agent = 'custom:' || (
    select v.id from custom_agent_versions v where v.agent_id = a.id order by v.seq desc limit 1)
from custom_agents a where a.built_in = 'pull_requests' and c.agent = 'pull_requests';
