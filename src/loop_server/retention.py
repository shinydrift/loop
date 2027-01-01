"""Deletes what people wrote, and what was read for them, after LOOP_KEEP_DAYS.

A conversation goes in whole parts, once nothing happened in one for that long, because the agent's
saved state holds all of a part. The empty rows stay. They say what an email or pull request was
already used for, and what the model cost.
"""

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

BATCH = 100


async def delete_old(pool: AsyncConnectionPool, days: int) -> int:
    """Empty every part of a conversation that is older than this. Returns how many."""
    emptied = 0
    while True:
        async with pool.connection() as conn, conn.transaction():
            found = await _empty_some(conn, days)
        emptied += found
        if found < BATCH:
            break
    async with pool.connection() as conn:
        for query in (
            "update emails set sender = '', subject = '' where run_id is null and sender <> '' "
            "and received_at < now() - make_interval(days => %s)",
            "delete from notes where removed_at < now() - make_interval(days => %s)",
            # A declined one may then be suggested again, as nothing is left to compare it with.
            "delete from suggestions where status not in ('waiting', 'approved', 'saving') "
            "and created_at < now() - make_interval(days => %s)",
            # Cases made from real work quote it. That they passed or not stays.
            "update eval_results e set answer = '', problems = '[]', verdicts = '[]', "
            "turns = '[]' "
            "from eval_runs r where r.id = e.run_id "
            "and (e.name like 'private/%%' or r.asked_by is not null) "
            "and e.answer || e.problems::text || e.verdicts::text || e.turns::text "
            "<> '[][][]' "
            "and r.finished_at < now() - make_interval(days => %s)",
            "update eval_runs set cases = '{}', goals = '[]', candidate = null "
            "where (cases <> '{}' or goals <> '[]' or candidate is not null) "
            "and finished_at < now() - make_interval(days => %s)",
            "delete from bad_answers where marked_at < now() - make_interval(days => %s)",
            "update goal_checks c set reason = '' from runs r where r.id = c.run_id "
            "and c.reason <> '' and r.finished_at < now() - make_interval(days => %s)",
            # An open one keeps what happened so far, however long it takes.
            "delete from work_items where closed_at < now() - make_interval(days => %s)",
            "delete from findings where created_at < now() - make_interval(days => %s)",
            "update schedules set task = '' "
            "where task <> '' and ended_at < now() - make_interval(days => %s)",
        ):
            await conn.execute(query, (days,))
    return emptied


async def _empty_some(conn: AsyncConnection, days: int) -> int:
    # Locking the threads keeps a new message from starting in a part that is being emptied.
    cur = await conn.execute(
        """
        select t.id as thread, old.part from threads t join lateral (
            select coalesce(r.part, 0) as part from runs r where r.thread_id = t.id
            group by 1
            having bool_and(r.finished_at is not null
                            and r.finished_at < now() - make_interval(days => %s))
               and bool_or(r.message <> '')) old on true
        where not exists (select 1 from runs r where r.thread_id = t.id and r.finished_at is null)
        limit %s for update of t skip locked
        """,
        (days, BATCH),
    )
    parts = await cur.fetchall()
    for row in parts:
        await _empty(conn, row["thread"], row["part"])
    return len(parts)


async def _empty(conn: AsyncConnection, thread, part: int) -> None:
    saved_as = f"{thread}:{part}" if part else str(thread)
    for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
        await conn.execute(f"delete from {table} where thread_id = %s", (saved_as,))
    runs = "(select id from runs where thread_id = %s and coalesce(part, 0) = %s)"
    for query in (
        f"update actions set args = '{{}}', note = null, result = null, slack_message = null "
        f"where run_id in {runs}",
        # What the model cost stays, for the reports.
        f"delete from run_events where kind <> 'model_call' and run_id in {runs}",
        f"delete from given_files where run_id in {runs}",
        f"delete from sent_files where run_id in {runs}",
        "update emails set sender = '', subject = '', draft = null, "
        f"skip_reason = coalesce(skip_reason, 'deleted') where run_id in {runs}",
        "update pull_requests set title = '', author = '', posted_at = coalesce(posted_at, now()) "
        f"where run_id in {runs}",
        "update runs set message = '', output = null, error = null, "
        "found_links = '{}', "
        f"delivered_at = coalesce(delivered_at, now()) where id in {runs}",
    ):
        await conn.execute(query, (thread, part))
    # What comes next must not go on from here.
    await conn.execute(
        "update threads set part = part + 1, handover = null, outside_text = false, "
        "outside_from = '{}' where id = %s and part = %s",
        (thread, part),
    )
