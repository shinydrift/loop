create table if not exists threads (
    id         uuid primary key,
    created_at timestamptz not null default now()
);

create table if not exists runs (
    id               uuid primary key,
    seq              bigint generated always as identity,
    thread_id        uuid not null references threads (id),
    status           text not null default 'queued'
                     check (status in ('queued', 'running', 'succeeded', 'failed')),
    message          text not null,
    output           text,
    error            text,
    attempt          int not null default 0,
    idempotency_key  text unique,
    available_at     timestamptz not null default now(),
    lease_token      uuid,
    lease_expires_at timestamptz,
    created_at       timestamptz not null default now(),
    finished_at      timestamptz
);

-- One active run per thread, enforced by the database.
create unique index if not exists runs_one_running_per_thread
    on runs (thread_id) where status = 'running';

create index if not exists runs_unfinished
    on runs (thread_id, seq) where status in ('queued', 'running');
