-- Which program sent a notice: Loom, or what its key is called. Empty if nobody knows.
alter table work_events add column sender text;
