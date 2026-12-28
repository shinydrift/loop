-- For all runs of a conversation, and all of a person. Without them, looking through earlier
-- conversations, and seeing whose notes need tidying, read every run there ever was.
create index runs_by_thread on runs (thread_id, seq);
create index runs_by_person on runs (requested_by, agent, thread_id);
