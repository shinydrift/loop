-- How the tools that loop brings may be used, where an admin chose something else than usual. Those
-- of connections have theirs in connection_tools. See toolbox.py.
create table tool_modes (
    -- What the model calls it.
    tool   text primary key,
    -- As in connection_tools, or 'off'.
    mode   text not null check (mode in ('off', 'ask', 'at_once', 'always')),
    set_by text not null,
    set_at timestamptz not null default now()
);
-- After this, db.py adds GitHub to the connections, with the tools that agents had before.
