-- How far each GitHub repository has been read.
create table repositories (
    name         text primary key,
    -- The newest pull request when watching began. Only later ones count as new.
    first_number int not null,
    -- When the most recently changed pull request seen so far was changed.
    seen_at      timestamptz not null
);

create table pull_requests (
    id         uuid primary key,
    repository text not null references repositories (name),
    number     int not null,
    title      text not null,
    author     text not null,
    run_id     uuid not null unique references runs (id),
    -- When Slack got the summary, and when to try next after it refused.
    posted_at  timestamptz,
    post_after timestamptz not null default now(),
    unique (repository, number)
);
create index pull_requests_unposted on pull_requests (post_after) where posted_at is null;

-- Which agent answers in a Slack conversation. One about a pull request has no tools.
alter table slack_conversations add column agent text not null default 'assistant';
