import asyncio
from contextlib import asynccontextmanager

import pytest
from langchain_core.messages import HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from scripted import ScriptedModel

from loop_server.agent import build_agent
from loop_server.conversations import Conversations
from loop_server.guard import Access, SpendMeter
from loop_server.worker import Worker, execute


def make_agent(queue, step=None):
    return build_agent(
        ScriptedModel(steps=[step.name] if step else []),
        AsyncPostgresSaver(queue.pool),
        queue,
        [step] if step else [],
        {step.name: Access.ALLOW} if step else {},
    )


@asynccontextmanager
async def serving(worker):
    stop = asyncio.Event()
    task = asyncio.create_task(worker.serve(stop))
    try:
        yield
    finally:
        stop.set()
        await task


async def finish(queue, *runs):
    async with asyncio.timeout(30):
        while True:
            current = [await queue.get(run.id) for run in runs]
            if all(run.finished_at for run in current):
                return current
            await asyncio.sleep(0.05)


async def test_a_thread_remembers_and_keeps_order(queue, settings):
    a = await queue.enqueue("one")
    b = await queue.enqueue("two", a.thread_id)
    other = await queue.enqueue("elsewhere")
    async with serving(Worker(queue, make_agent(queue), settings)):
        done = await finish(queue, a, b, other)
    assert [r.output for r in done] == ["answer 1: one", "answer 2: two", "answer 1: elsewhere"]


async def test_failed_attempt_is_retried_without_repeating_the_message(queue, settings):
    calls = 0

    @tool
    async def flaky() -> str:
        """Fails once."""
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ConnectionError("network down")
        return "ok"

    agent = make_agent(queue, flaky)
    run = await queue.enqueue("try")
    async with serving(Worker(queue, agent, settings)):
        [done] = await finish(queue, run)
    assert (done.status, done.attempt, done.error) == ("succeeded", 2, None)
    state = await agent.aget_state({"configurable": {"thread_id": str(run.thread_id)}})
    assert sum(isinstance(m, HumanMessage) for m in state.values["messages"]) == 1


async def test_run_fails_after_its_last_attempt(queue, settings):
    @tool
    async def broken() -> str:
        """Always fails."""
        raise ConnectionError("network down")

    settings = settings.model_copy(update={"max_attempts": 2})
    run = await queue.enqueue("try")
    async with serving(Worker(queue, make_agent(queue, broken), settings)):
        [done] = await finish(queue, run)
    assert (done.status, done.attempt) == ("failed", 2)
    assert "network down" in done.error


async def test_step_limit_fails_the_run_at_once(queue, settings):
    settings = settings.model_copy(update={"max_steps": 1})
    run = await queue.enqueue("go")
    async with serving(Worker(queue, make_agent(queue), settings)):
        [done] = await finish(queue, run)
    assert (done.status, done.attempt) == ("failed", 1)


async def test_result_saved_before_a_crash_is_not_recomputed(queue, settings):
    run = await queue.enqueue("once")
    agent = make_agent(queue)
    meter = SpendMeter(queue, settings, settings.price(), run.id)
    first = await execute(agent, run, settings.max_steps, meter, Conversations(queue.pool))
    agent.ainvoke = None  # calling the agent again would raise
    assert await execute(agent, run, settings.max_steps, meter, Conversations(queue.pool)) == first


@pytest.fixture
def slow():
    started = asyncio.Event()

    @tool
    async def wait() -> str:
        """Never returns."""
        started.set()
        await asyncio.sleep(600)
        return "ok"

    return wait, started


async def test_clean_shutdown_hands_the_run_back(queue, settings, slow):
    step, started = slow
    run = await queue.enqueue("long job")
    async with serving(Worker(queue, make_agent(queue, step), settings)):
        await asyncio.wait_for(started.wait(), 10)
    current = await queue.get(run.id)
    assert (current.status, current.attempt) == ("queued", 0)


async def test_live_worker_keeps_a_run_longer_than_its_lease(queue, settings, slow):
    step, started = slow
    settings = settings.model_copy(update={"lease_seconds": 0.8})
    await queue.enqueue("long job")
    async with serving(Worker(queue, make_agent(queue, step), settings)):
        await asyncio.wait_for(started.wait(), 10)
        await asyncio.sleep(2)
        assert await queue.claim(1, 5) is None


async def test_worker_stops_when_it_loses_the_lease(queue, settings, slow):
    step, started = slow
    await queue.enqueue("long job")
    run = await queue.claim(settings.lease_seconds, 5)
    task = asyncio.create_task(Worker(queue, make_agent(queue, step), settings).process(run))
    await asyncio.wait_for(started.wait(), 10)
    async with queue.pool.connection() as conn:
        await conn.execute("update runs set lease_token = gen_random_uuid()")
    await asyncio.wait_for(task, 5)
    assert (await queue.get(run.id)).status == "running"
