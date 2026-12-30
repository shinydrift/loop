-- Files that an agent handed over with its answer, for people to download.
create table given_files (
    id uuid primary key default gen_random_uuid(),
    run_id uuid not null references runs(id),
    -- Its path among the files of the conversation.
    name text not null,
    data bytea not null,
    given_at timestamptz not null default now(),
    unique (run_id, name)
);
