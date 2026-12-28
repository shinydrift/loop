-- Skills that admins write by asking loop. Every version is kept, and the newest one counts, before
-- a skill of the same name in the server's folder.
create table skill_versions (
    seq         bigint generated always as identity primary key,
    name        text not null,
    description text not null,
    text        text not null,
    -- Someone took it away. The one in the folder counts again, if there is one.
    is_removed  boolean not null default false,
    saved_by    text not null,
    created_at  timestamptz not null default now()
);
create index skill_versions_by_name on skill_versions (name, seq);

-- What admins want from loop itself, for everyone. Without a version, nothing is added, and its
-- skills are those in LOOP_ASSISTANT_SKILLS.
create table assistant_versions (
    seq        bigint generated always as identity primary key,
    wishes     text not null,
    skills     text[] not null,
    saved_by   text not null,
    created_at timestamptz not null default now()
);

-- A paused agent does nothing until someone resumes it.
alter table custom_agents add column paused_at timestamptz;
