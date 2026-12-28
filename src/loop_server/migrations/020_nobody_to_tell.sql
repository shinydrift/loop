-- Slack looks for finished runs that it was not told about. Those that nobody in Slack waits for, such
-- as runs for emails, would stay among them forever, and make each look slower than the one before.
create function skip_delivery() returns trigger language plpgsql as $$
begin
    if new.post_to is null and (new.purpose is not null or not exists (
        select 1 from slack_conversations where thread_id = new.thread_id
    )) then
        new.delivered_at := now();
    end if;
    return new;
end $$;
create trigger runs_skip_delivery before update on runs
    for each row when (old.finished_at is null and new.finished_at is not null
                       and new.delivered_at is null)
    execute function skip_delivery();
