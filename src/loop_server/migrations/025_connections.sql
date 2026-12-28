-- Other systems that admins connected by asking loop, over MCP.
create table connections (
    -- In the names of sign-ins too, so that a new connection never gets those of an earlier one.
    id         uuid primary key,
    name       text not null,
    url        text not null,
    -- 'none', 'account' for a sign-in at the service, or 'key'. Always each person's own.
    sign_in    text not null,
    -- The site that links in answers may lead to, if any.
    links_to   text,
    -- What loop is at the service's sign-in, encrypted like sign_ins.
    app        bytea,
    added_by   text not null,
    created_at timestamptz not null default now(),
    removed_at timestamptz
);
create unique index connections_name on connections (name) where removed_at is null;

-- The tools that admins switched on, word for word as they were shown.
create table connection_tools (
    connection_id uuid not null references connections (id),
    name          text not null,
    tool          jsonb not null,
    -- 'ask' before each use, 'at_once', or 'always', which is at once whatever the agent read.
    mode          text not null,
    set_by        text not null,
    set_at        timestamptz not null default now(),
    -- What the service says about it now, if that is something else. It cannot be used then.
    changed_to    jsonb,
    changed_told  boolean not null default true,
    primary key (connection_id, name)
);

-- Which systems the text came from that outside_text is about: names of connections, or 'other'.
alter table threads add column outside_from text[] not null default '{}';
alter table runs add column outside_from text[] not null default '{}';
update threads set outside_from = '{other}' where outside_text;
update runs set outside_from = '{other}' where outside_text;
