-- What else the header of a skill says: license, compatibility, metadata and allowed_tools.
alter table skill_versions add column header jsonb not null default '{}';
-- Its other files: for each path, the hash and size of what is in it. Null means those in the
-- server's folder, if that has a skill of this name.
alter table skill_versions add column files jsonb;

-- What is in the files, once for all versions and skills that have the same.
create table skill_files (
    hash text primary key,
    data bytea not null
);
