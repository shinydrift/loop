-- A conversation goes on for as long as people like, in parts. The model sees only the last part.
-- handover says what the parts before it were about.
alter table threads add column part int not null default 0, add column handover text;

alter table runs
    -- The part it belongs to, from when it starts.
    add column part int,
    -- Set for a run that this server started for itself, whose answer nobody is waiting for.
    add column purpose text,
    -- What the model is told about the person in this run. Kept only until the run is over, so
    -- that it stays the same after a crash or a wait.
    add column notes text;

create function drop_notes() returns trigger language plpgsql as $$
begin
    new.notes := null;
    return new;
end $$;
create trigger runs_drop_notes before update on runs
    for each row when (new.finished_at is not null) execute function drop_notes();

-- For looking through earlier conversations.
create index runs_words on runs
    using gin (to_tsvector('english', message || ' ' || coalesce(output, '')));
create index run_events_model_calls on run_events (created_at) where kind = 'model_call';
