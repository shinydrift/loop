-- What Slack calls the channels in which people talked to loop, for them to choose one from in the
-- web application. Without a name if loop may not see it.
create table slack_channels (
    channel   text primary key,
    name      text,
    looked_at timestamptz not null default now()
);

-- "by" is a time of day, in minutes after midnight, by which an agent's booked answers are there.
alter table goals drop constraint goals_measure_check;
alter table goals add constraint goals_measure_check
    check (measure in ('failed', 'time', 'cost', 'runs', 'drafts', 'by', 'read'));
