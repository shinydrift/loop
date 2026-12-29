-- Keys for the API that people make for themselves in the web application. Those in the settings go
-- on working beside them.
create table api_keys (
    id           uuid primary key,
    person       text not null,
    -- What it is for, in their own words.
    name         text not null,
    -- The key itself is shown once and kept nowhere.
    key_hash     bytea not null unique,
    read_only    boolean not null,
    created_at   timestamptz not null default now(),
    expires_at   timestamptz not null,
    last_used_at timestamptz
);
create index on api_keys (person);
