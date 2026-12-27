import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from scripted import ScriptedModel
from test_crash import until
from test_worker import finish, serving

from loop_server.agent import ACCESS, build_agent
from loop_server.schedules import (
    MAX_PER_THREAD,
    BadSchedule,
    Schedules,
    next_time,
    schedule_tools,
    time_at,
)
from loop_server.worker import Worker


@pytest.fixture
def schedules(queue):
    return Schedules(queue.pool)


async def make_due(queue):
    async with queue.pool.connection() as conn:
        await conn.execute("update schedules set next_at = now() - interval '3 hours'")


async def book(schedules, run, key="k", minutes=5, cron=None, timezone="UTC"):
    return await schedules.book(
        run.id, key, "check the release", None if cron else minutes, cron, timezone
    )


async def test_the_agent_books_its_own_follow_up_and_it_runs_once(queue, settings, schedules):
    model = ScriptedModel(
        steps=["schedule_task"], args={"task": "check the release", "in_minutes": 5}
    )
    tools = schedule_tools(schedules)
    agent = build_agent(model, AsyncPostgresSaver(queue.pool), queue, tools, ACCESS)
    run = await queue.enqueue("follow up", requested_by="U1")
    worker = Worker(queue, agent, settings)

    async def followed_up():
        runs = await queue.list_thread(run.thread_id)
        return len(runs) == 2 and runs[1].finished_at and runs[1]

    async with serving(worker):
        await finish(queue, run)
        [booked] = await schedules.active(run.id)
        assert timedelta(minutes=4) < booked.next_at - datetime.now(UTC) <= timedelta(minutes=5)
        model.steps = []
        assert len(await queue.list_thread(run.thread_id)) == 1
        await make_due(queue)
        later = await until(followed_up, 15)
        await asyncio.sleep(0.3)
    assert (later.status, later.requested_by) == ("succeeded", "U1")
    assert "check the release" in later.message
    assert await schedules.active(run.id) == []
    assert len(await queue.list_thread(run.thread_id)) == 2


async def test_repeating_work_runs_once_for_missed_turns_and_never_piles_up(queue, schedules):
    run = await queue.enqueue("x")
    await book(schedules, run, cron="0 * * * *")
    await make_due(queue)
    fired = await asyncio.gather(*(schedules.fire_due() for _ in range(5)))
    assert fired.count(True) == 1
    [booked] = await schedules.active(run.id)
    assert booked.next_at > datetime.now(UTC)
    # The first turn is still unfinished, so the next one is skipped.
    await make_due(queue)
    assert await schedules.fire_due()
    assert len(await queue.list_thread(run.thread_id)) == 2


async def test_repeating_a_booking_call_books_nothing_new(queue, schedules):
    run = await queue.enqueue("x")
    assert (await book(schedules, run)).id == (await book(schedules, run)).id


async def test_a_conversation_sees_only_its_own_schedules(queue, schedules):
    mine, other = await queue.enqueue("a"), await queue.enqueue("b")
    booked = await book(schedules, mine)
    assert await schedules.active(other.id) == []
    assert not await schedules.cancel(other.id, booked.id)
    assert await schedules.cancel(mine.id, booked.id)
    await make_due(queue)
    assert not await schedules.fire_due()


async def test_limits(queue, schedules):
    run = await queue.enqueue("x")
    for cron in ("* * * * *", "0,5 9 * * *", "nonsense", "0 0 30 2 *", "0 0 9 * * *"):
        with pytest.raises(BadSchedule):
            await book(schedules, run, cron=cron)
    for bad in ({"minutes": 0}, {"timezone": "Mars/Base"}, {"timezone": "../etc/passwd"}):
        with pytest.raises(BadSchedule):
            await book(schedules, run, **bad)
    results = await asyncio.gather(
        *(book(schedules, run, key=str(i)) for i in range(MAX_PER_THREAD + 3)),
        return_exceptions=True,
    )
    assert sum(isinstance(r, BadSchedule) for r in results) == 3


def test_cron_follows_local_time_across_a_clock_change():
    before = datetime(2027, 3, 13, 20, tzinfo=UTC)  # New York moves its clocks on 14 March
    first = next_time("0 9 * * *", "America/New_York", before)
    assert first == datetime(2027, 3, 14, 13, tzinfo=UTC)
    earlier = next_time("0 9 * * *", "America/New_York", before - timedelta(days=1))
    assert earlier == datetime(2027, 3, 13, 14, tzinfo=UTC)


def test_a_day_and_time_is_on_the_persons_clock():
    # The case that went wrong: written on Sunday at 00:57 in New York, for "tomorrow at 9:00".
    now, there = datetime(2026, 12, 27, 5, 57, tzinfo=UTC), "America/New_York"
    assert time_at("2026-12-28 09:00", there, now) == datetime(2026, 12, 28, 14, tzinfo=UTC)
    summer = time_at("2027-07-01T09:00", there, now)
    assert summer == datetime(2027, 7, 1, 13, tzinfo=UTC)
    # A model that guesses the date is told what day it is.
    for wrong in ("2024-05-02 09:00", "2026-12-27 00:30", "2028-06-01 09:00"):
        with pytest.raises(BadSchedule, match="It is Sun 27 Dec 2026 00:57 in America/New_York"):
            time_at(wrong, there, now)
    for unclear in ("2026-12-28", "9:00", "tomorrow", "2026-12-28 09:00+01:00"):
        with pytest.raises(BadSchedule, match="without an offset"):
            time_at(unclear, there, now)


async def test_the_agent_books_a_day_and_time(queue, settings, schedules):
    day = (datetime.now(UTC) + timedelta(days=3)).date()
    args = {"task": "budget", "at": f"{day} 14:00", "timezone": "Asia/Kolkata"}
    model = ScriptedModel(steps=["schedule_task"], args=args)
    agent = build_agent(
        model, AsyncPostgresSaver(queue.pool), queue, schedule_tools(schedules), ACCESS
    )
    run = await queue.enqueue("remind me", requested_by="U1")
    async with serving(Worker(queue, agent, settings)):
        await finish(queue, run)
    [booked] = await schedules.active(run.id)
    assert booked.next_at.astimezone(UTC) == datetime(
        day.year, day.month, day.day, 8, 30, tzinfo=UTC
    )
    [done] = [event for event in await queue.list_events(run.id) if event.kind == "tool_finished"]
    assert f"{day:%a %d %b %Y} 14:00 Asia/Kolkata" in done.detail["result"]
    assert "It is " in done.detail["result"]


async def test_a_time_needs_a_timezone_and_nothing_else(queue, schedules):
    run = await queue.enqueue("x")
    with pytest.raises(BadSchedule, match="which timezone"):
        await schedules.book(run.id, "k", "x", None, None, None, "2027-01-31 09:00")
    for minutes, cron in ((5, None), (None, "0 9 * * *")):
        with pytest.raises(BadSchedule, match="exactly one"):
            await schedules.book(run.id, "k", "x", minutes, cron, "UTC", "2027-01-31 09:00")
