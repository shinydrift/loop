-- The same for the runs before. On its own, as it can take a while and must not lock the table.
update runs set delivered_at = finished_at
where finished_at is not null and delivered_at is null and post_to is null
  and (purpose is not null
       or not exists (select 1 from slack_conversations c where c.thread_id = runs.thread_id));
