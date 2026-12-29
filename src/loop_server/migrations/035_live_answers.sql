-- What the model has written so far, for someone who follows a run while it works. Only the latest
-- text of a run, and only until the run is over. Not worth keeping through a crash.
create unlogged table live_answers (
    run_id uuid primary key references runs (id) on delete cascade,
    -- The message of the model that this is the text of. Another one starts over.
    message text not null,
    text    text not null
);

-- Whether anyone could follow the answer while it is written.
alter table runs add column is_live boolean not null default false;
