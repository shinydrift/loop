-- Something can happen to a work item without a run: a program or its owner says so. Then an agent
-- looks at it.
alter table work_items
    -- When to have an agent look at it, if that is planned.
    add column wake_at timestamptz,
    -- The last run that was started for that.
    add column woken_by uuid references runs (id),
    add column woken_at timestamptz;
create index work_items_wake on work_items (wake_at) where wake_at is not null;

alter table work_events
    drop constraint work_events_kind_check,
    add constraint work_events_kind_check
        check (kind in ('opened', 'asked_again', 'noted', 'notice', 'told', 'done', 'dropped',
                        'reopened')),
    -- A program can use the key that belongs to nobody.
    drop constraint work_events_check,
    add constraint work_events_check
        check (run_id is not null or person is not null or kind = 'notice');
-- A notice that is sent again counts once.
create unique index work_events_notice on work_events (item_id, call_id) where run_id is null;
