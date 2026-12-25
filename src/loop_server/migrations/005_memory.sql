-- What the agent has been taught, one short note per row. Nothing is ever deleted.
create table notes (
    id          bigint generated always as identity primary key,
    -- Whose notes: an inbox address, a Slack user id, or "api".
    owner       text not null,
    text        text not null,
    -- "told": a person said it, and only a person can remove it. "learned": the agent worked
    -- it out, and may merge or drop it.
    source      text not null check (source in ('told', 'learned')),
    created_at  timestamptz not null default now(),
    removed_at  timestamptz,
    -- The tool call that wrote it, so a repeated call writes nothing new.
    written_by  text unique
);
create index notes_active on notes (owner, id) where removed_at is null;

-- Look again at edited replies sent before there was a memory, so it learns from them too.
update emails set sent_match = null, checked_at = null
where sent_match < 1 and filed_at > now() - interval '14 days';
