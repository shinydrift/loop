-- Up to which message of its Slack thread a conversation knows what people wrote there.
alter table slack_conversations add column read_to numeric not null default 0;

-- Set once the agent was shown what others wrote in the Slack thread without asking it. As with
-- messages from others, nobody's own access is used in the conversation from then on.
alter table threads add column others_wrote boolean not null default false;
