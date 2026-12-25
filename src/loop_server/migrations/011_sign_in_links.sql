-- Links that people were sent to connect an account. Each works once, and a new one ends the last.
create table sign_in_links (
    person     text not null,
    service    text not null,
    state_hash bytea not null unique,
    -- What proves to the service that the one who asked also finishes, encrypted like sign_ins.
    secret     bytea not null,
    expires_at timestamptz not null,
    primary key (person, service)
);
