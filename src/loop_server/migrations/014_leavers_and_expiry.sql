-- A question that nobody answered in time.
alter table actions drop constraint actions_status_check;
alter table actions add constraint actions_status_check
    check (status in ('pending', 'approved', 'rejected', 'executing',
                      'done', 'failed', 'cancelled', 'expired'));
