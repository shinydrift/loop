-- What was said in a test, so that it can be shown like any conversation: for each message what it
-- says, whether that is plain text and not Markdown, the answer, and the tools that were used.
-- Empty for older results, which only have their answer.
alter table eval_results add column turns jsonb not null default '[]';
