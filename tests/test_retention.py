"""Deleting old conversations, and nothing else."""

import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from pydantic import ValidationError
from test_worker import finish, make_agent, serving

from loop_server.config import Settings
from loop_server.memory import Memory
from loop_server.retention import delete_old
from loop_server.worker import Worker


async def sql(queue, query, *values):
    async with queue.pool.connection() as conn:
        return await conn.execute(query, values)


async def test_old_conversations_are_emptied(queue, settings):
    async with serving(Worker(queue, make_agent(queue), settings)):
        old = await queue.enqueue("secret one")
        mixed = await queue.enqueue("secret two")
        await finish(queue, old, mixed)
        later = await queue.enqueue("still going", mixed.thread_id)
        await finish(queue, later)
        for run in (old, mixed):
            await sql(
                queue,
                "update runs set finished_at = now() - interval '40 days' where id = %s",
                run.id,
            )
        kept = await Memory(queue.pool).add("a@x.test", "kept")
        gone = await Memory(queue.pool).add("a@x.test", "gone")
        await sql(
            queue, "update notes set removed_at = now() - interval '40 days' where id = %s", gone.id
        )
        assert await delete_old(queue.pool, 50) == 0
        assert await delete_old(queue.pool, 30) == 1
        assert await delete_old(queue.pool, 30) == 0
        # A new message there begins afresh.
        [fresh] = await finish(queue, await queue.enqueue("hello", old.thread_id))
    assert (await queue.get(old.id)).message == "" and (await queue.get(old.id)).output is None
    assert (await queue.get(mixed.id)).message == "secret two"
    assert fresh.output == "answer 1: hello"
    saver = AsyncPostgresSaver(queue.pool)
    for thread, there in ((old.thread_id, False), (mixed.thread_id, True)):
        found = await saver.aget_tuple({"configurable": {"thread_id": str(thread)}})
        assert bool(found) == there
    notes = await Memory(queue.pool).notes("a@x.test", removed=True)
    assert [note.id for note in notes] == [kept.id]
    assert (await queue.spent(old.id))[0] == 1  # What it cost stays.


async def test_emails_and_pull_requests_are_emptied_but_not_taken_again(queue):
    run = await queue.enqueue("New email", agent="email")
    pull = await queue.enqueue("New pull request", agent="pull_requests")
    await sql(queue, "insert into mailboxes values ('a@x.test', '')")
    await sql(
        queue,
        "insert into emails (id, mailbox, message_id, conversation, sender, subject, received_at, "
        "run_id, draft) values (gen_random_uuid(), 'a@x.test', 'm', 'c', 'eve@x.test', 'Hi', "
        "now(), %s, 'secret')",
        run.id,
    )
    await sql(
        queue,
        "insert into pull_requests (id, repository, number, title, author, run_id) "
        "values (gen_random_uuid(), 'a/b', 1, 'secret', 'eve', %s)",
        pull.id,
    )
    await sql(
        queue,
        "update runs set status = 'succeeded', finished_at = now() - interval '40 days'",
    )
    assert await delete_old(queue.pool, 30) == 2
    email = await (await sql(queue, "select * from emails")).fetchone()
    assert (email["message_id"], email["sender"], email["draft"]) == ("m", "", None)
    row = await (await sql(queue, "select * from pull_requests")).fetchone()
    assert (row["number"], row["title"]) == (1, "") and row["posted_at"]


def test_a_time_that_is_too_short_is_refused():
    with pytest.raises(ValidationError, match="30 days"):
        Settings(_env_file=None, database_url="x", keep_days=7)
