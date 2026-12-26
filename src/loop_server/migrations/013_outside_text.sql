-- Set once the agent read text here that others wrote and that could be meant to steer it, such as
-- a GitHub issue. From then on, more waits for a person's yes, and answers get fewer links. For a
-- thread, it is about the current part. A run keeps it, for when it is found again later.
alter table threads add column outside_text boolean not null default false;
alter table runs add column outside_text boolean not null default false;

-- Nobody noted before which runs read GitHub, but a private conversation has one that did.
update threads set outside_text = true where private_to is not null;
update runs set outside_text = true
    where thread_id in (select id from threads where private_to is not null);
