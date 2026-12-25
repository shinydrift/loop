-- People are known by their email address, in lower case, so that they are the same person in
-- every system that is added. Before, it was their Slack user id. slack.py replaces the ids that
-- are still in here when it starts, because only Slack knows whose they are.
alter table roles rename column user_id to person;
alter table sign_ins rename column user_id to person;
