-- Which agent carries a run out. The email agent has only the email tools.
alter table runs add column agent text not null default 'assistant';

-- How far each inbox has been read, as a bookmark only its email service understands.
create table mailboxes (
    address text primary key,
    bookmark text not null
);

create table emails (
    id           uuid primary key,
    mailbox      text not null references mailboxes (address),
    seq          bigint generated always as identity,
    -- The email service's own ids.
    message_id   text not null,
    conversation text not null,
    sender       text not null,
    subject      text not null,
    received_at  timestamptz not null,
    -- Empty when the email was left alone without asking the model.
    run_id       uuid unique references runs (id),
    draft        text,
    skip_reason  text,
    -- When the draft was put in the mailbox.
    filed_at     timestamptz,
    -- How much of the draft was in the reply the owner sent, from 0 to 1.
    sent_match   real,
    -- When the mailbox was last searched for that reply.
    checked_at   timestamptz,
    unique (mailbox, message_id)
);
create index emails_by_conversation on emails (mailbox, conversation, seq);
create index emails_unfiled on emails (seq)
    where draft is not null and skip_reason is null and filed_at is null;
