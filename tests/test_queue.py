import asyncio
import re
from pathlib import Path

import psycopg
import pytest

from loop_server import db
from loop_server.memory import Memory


async def expire(queue: db.RunQueue) -> None:
    async with queue.pool.connection() as conn:
        await conn.execute("update runs set lease_expires_at = now() - interval '1 second'")


async def test_concurrent_claims_never_share_a_run_or_a_thread(queue):
    first = await queue.enqueue("0")
    for i in range(1, 4):
        await queue.enqueue(str(i), first.thread_id)
    for i in range(4):
        await queue.enqueue(f"other {i}")
    claims = [r for r in await asyncio.gather(*(queue.claim(30, 5) for _ in range(20))) if r]
    # A claim can lose a race and return nothing, so collect the rest one by one.
    while run := await queue.claim(30, 5):
        claims.append(run)
    assert len({r.id for r in claims}) == len({r.thread_id for r in claims}) == len(claims) == 5
    assert first.id in {r.id for r in claims}


async def test_an_old_lease_cannot_change_the_run(queue):
    await queue.enqueue("x")
    old = await queue.claim(30, 5)
    await expire(queue)
    new = await queue.claim(30, 5)
    assert new.id == old.id
    assert await queue.renew(old, 30) == "lost"
    assert not await queue.succeed(old, "stale")
    assert await queue.succeed(new, "fresh")
    assert (await queue.get(new.id)).output == "fresh"


async def test_a_run_that_always_kills_its_worker_is_failed(queue):
    run = await queue.enqueue("x")
    for _ in range(2):
        assert await queue.claim(30, 2)
        await expire(queue)
    assert await queue.claim(30, 2) is None
    assert (await queue.get(run.id)).status == "failed"


async def test_people_take_turns(queue):
    for i in range(5):
        await queue.enqueue(f"a{i}", requested_by="ann@x.test")
    await queue.enqueue("b", requested_by="ben@x.test")
    mail = [await queue.enqueue("m", requested_by="ann@x.test", agent="email") for _ in range(2)]
    await queue.enqueue("api")
    claimed = [(await queue.claim(30, 5)).message for _ in range(5)]
    # The emails to Ann count as one more person, as strangers sent them.
    assert claimed == ["a0", "b", "m", "api", "a1"]
    rest = [(await queue.claim(30, 5)).message for _ in range(4)]
    assert rest == ["m", "a2", "a3", "a4"]
    assert (await queue.get(mail[1].id)).status == "running"


async def test_one_person_cannot_fill_a_worker(queue):
    for i in range(4):
        await queue.enqueue(f"a{i}", requested_by="ann@x.test")
    held = []
    for _ in range(3):
        held.append((await queue.claim(30, 5, held, 3)).id)
    assert await queue.claim(30, 5, held, 3) is None
    ben = await queue.enqueue("b", requested_by="ben@x.test")
    assert (await queue.claim(30, 5, held, 3)).id == ben.id
    # Another worker has places of its own.
    assert (await queue.claim(30, 5, [], 3)).message == "a3"


async def test_only_what_slack_waits_for_stays_undelivered(queue):
    waiting = await queue.enqueue("in Slack")
    async with queue.pool.connection() as conn:
        await conn.execute(
            "insert into slack_conversations values (%s, 'D1', '1.0')", (waiting.thread_id,)
        )
    scheduled = await queue.enqueue("by itself")
    async with queue.pool.connection() as conn:
        await conn.execute("update runs set post_to = 'C1' where id = %s", (scheduled.id,))
    other = await queue.enqueue("from the API")
    while run := await queue.claim(30, 5):
        await queue.succeed(run, "done")
    told = [(await queue.get(r.id)).delivered_at for r in (waiting, scheduled, other)]
    assert told[:2] == [None, None] and told[2]


@pytest.fixture
def new_columns(queue, database_url):
    """Does what a later version could: gives every table one more column."""
    with psycopg.connect(database_url, autocommit=True) as conn:
        tables = conn.execute(
            "select tablename from pg_tables where schemaname = 'public' "
            "and tablename not like 'checkpoint%'"
        ).fetchall()

        def change(what: str) -> None:
            for (table,) in tables:
                conn.execute(f"alter table {table} {what}")

        yield lambda: change("add column later text not null default 'x'")
        change("drop column if exists later")


async def test_a_program_goes_on_while_a_later_version_changes_the_database(queue, new_columns):
    async def use_everything():
        run = await queue.enqueue("x", requested_by="ann@x.test", idempotency_key=None)
        again = await queue.enqueue("y", idempotency_key="k")
        assert (await queue.enqueue("y", idempotency_key="k")).id == again.id
        claimed = await queue.claim(30, 5)
        action = await queue.propose_action(claimed.id, "c", "send", {})
        await queue.propose_action(claimed.id, "c", "send", {})
        await queue.decide(claimed.id, action.id, True)
        assert len(await queue.list_actions(claimed.id)) == 1
        assert await queue.list_events(claimed.id)
        await queue.stop(claimed.id)
        await queue.mark_stopped(claimed)
        await queue.stop(run.id)
        await queue.stop(again.id)
        assert len(await queue.list_thread(run.thread_id)) == 1
        await Memory(queue.pool).add("ann@x.test", f"Note {run.id}")
        assert await Memory(queue.pool).notes("ann@x.test")
        async with queue.pool.connection() as conn:
            await conn.execute("update runs set idempotency_key = null")

    # First, so that every connection has prepared its statements for the tables as they were.
    await use_everything()
    new_columns()
    await use_everything()


def test_no_query_asks_for_whatever_columns_there_are():
    # See columns() in db.py. Parts of a query that name their own columns may.
    for file in Path(db.__file__).parent.glob("*.py"):
        found = re.findall(
            r"(?i)returning \*|select \* from [a-z]\w*|\b(?!v\.)\w+\.\* ", file.read_text()
        )
        assert not found, file


async def test_a_change_to_the_database_waits_without_holding_up_others(
    queue, database_url, monkeypatch
):
    monkeypatch.setattr(db, "LOCK_SECONDS", 1)
    monkeypatch.setattr(db, "LOCK_PAUSE", 1)
    change = "alter table notes add column later text; alter table notes drop column later"
    async with (
        queue.pool.connection() as busy,
        await psycopg.AsyncConnection.connect(database_url, autocommit=True) as conn,
    ):
        try:
            async with busy.transaction():
                await busy.execute("select 1 from notes")
                task = asyncio.create_task(db._apply(conn, "test", change))
                await asyncio.sleep(0.5)
                # This one waits behind the change, until that gives up.
                async with asyncio.timeout(3):
                    await Memory(queue.pool).notes("x")
                assert not task.done()
            await asyncio.wait_for(task, 10)
        finally:
            await conn.execute("delete from migrations where name = 'test'")
