-- Set for a run in which the assistant asks an agent that someone made. The run that asked waits
-- for it, and the two count as one for the limit on what a run may spend.
alter table runs add column asked_by uuid references runs (id);
create index runs_asked_by on runs (asked_by) where asked_by is not null;
