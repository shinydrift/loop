-- The browsers that are signed in to loop's web application. The timezone is the person's own.
create table visits (
    visit_hash bytea primary key,
    person     text not null,
    timezone   text not null,
    expires_at timestamptz not null
);

-- People who may no longer use loop. Their Google account may go on working, and would let them back
-- in to read what they once asked.
create table leavers (
    person  text primary key,
    left_at timestamptz not null default now()
);

-- For the list of conversations, which begins with the newest and leaves out what loop does for
-- itself.
create index runs_newest on runs (seq desc) where asked_by is null and purpose is null;
