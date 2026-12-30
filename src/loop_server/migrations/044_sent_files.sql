-- Files that came with a message in Slack or an email. The agent gets them with it.
create table sent_files (
    id uuid primary key default gen_random_uuid(),
    run_id uuid not null references runs(id),
    -- Their order in the message.
    position int not null,
    name text not null,
    -- Null if the agent does not get it. Then there is a reason.
    data bytea,
    problem text not null default '',
    unique (run_id, position)
);
