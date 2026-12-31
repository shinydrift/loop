-- loop asks Loom what changed in the records that open work items are about. See changes.py.

-- How far it has read, for each person and type of record, as Loom shows each person something else.
create table loom_places (
    person      text not null,
    object_type text not null,
    cursor      text not null,
    primary key (person, object_type)
);

-- What Loom calls a change that a run made there, so that a work item is not woken by its own.
create table loom_edits (
    edit_id text primary key,
    run_id  uuid not null references runs (id) on delete cascade
);
create index loom_edits_run on loom_edits (run_id);
