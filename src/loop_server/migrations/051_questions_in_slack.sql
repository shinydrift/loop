-- The message in Slack that asks about an action, for as long as it does not show what became of it:
-- its channel, ts and blocks, and "waiting", the number of other questions that it says are open.
alter table actions add column slack_message jsonb;
create index actions_in_slack on actions (run_id) where slack_message is not null;
