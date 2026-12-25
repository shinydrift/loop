import asyncio

from loop_server.db import RunQueue


async def expire(queue: RunQueue) -> None:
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
