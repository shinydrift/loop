-- Links that loop sent to people in Slack, to open its pages. Each works once, and a new one ends
-- the last. The timezone is the person's own, from Slack.
create table page_links (
    person     text primary key,
    link_hash  bytea not null unique,
    timezone   text not null,
    expires_at timestamptz not null
);

-- The browsers in which people opened loop's pages.
create table page_visits (
    visit_hash bytea primary key,
    person     text not null,
    timezone   text not null,
    expires_at timestamptz not null
);

-- For the list of conversations, which begins with the newest and leaves out what loop does for
-- itself.
create index runs_newest on runs (seq desc) where asked_by is null and purpose is null;
