-- The accounts that people connected. "secret" is encrypted, with a key that is not in here.
create table sign_ins (
    user_id      text not null,
    service      text not null,
    account      text not null,
    secret       bytea not null,
    connected_at timestamptz not null default now(),
    primary key (user_id, service)
);

-- Set once an agent used this person's account in the conversation. What it read stays in there,
-- so nobody else can go on with it.
alter table threads add column private_to text;
