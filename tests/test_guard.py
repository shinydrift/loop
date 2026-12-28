"""The phase 2 promises, checked with a scripted model that always tries its luck."""

import asyncio
import subprocess
from datetime import UTC, datetime, time
from decimal import Decimal

import pytest
from langchain_core.tools import tool
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from scripted import ScriptedModel
from test_crash import start_worker, until
from test_worker import finish, serving

from loop_server.agent import ACCESS, build_agent, make_tools
from loop_server.config import KNOWN_PRICES, Settings
from loop_server.db import NotPending
from loop_server.guard import Access, cost_of
from loop_server.worker import MAX_NIGHTS, Worker


class Outbox:
    def __init__(self):
        self.sent = 0
        self.fails = False
        outbox = self

        @tool
        async def send() -> str:
            """Send the email."""
            outbox.sent += 1
            if outbox.fails:
                raise ConnectionError("mail server hung up")
            return "sent"

        self.send = send


@pytest.fixture
def outbox():
    return Outbox()


def make_worker(queue, settings, steps, tools, access):
    model = ScriptedModel(steps=steps)
    agent = build_agent(model, AsyncPostgresSaver(queue.pool), queue, tools, access)
    return Worker(queue, agent, settings)


async def waiting(queue, run):
    async def check():
        return (await queue.get(run.id)).status == "waiting"

    await until(check, 15)
    return [a for a in await queue.list_actions(run.id) if a.status == "pending"]


async def kinds(queue, run):
    return [event.kind for event in await queue.list_events(run.id)]


async def put_off(queue, run):
    """Wait until a daily limit stopped the run."""

    async def check():
        current = await queue.get(run.id)
        assert not current.finished_at, current.error
        return current.status == "queued" and current.available_at > datetime.now(UTC) and current

    return await until(check, 15)


async def replies(worker, run):
    config = {"configurable": {"thread_id": str(run.thread_id)}}
    state = await worker.agents["assistant"].aget_state(config)
    return [m.text for m in state.values["messages"] if m.type == "tool"]


async def test_a_send_is_held_until_approved(queue, settings, outbox):
    worker = make_worker(queue, settings, ["send"], [outbox.send], {"send": Access.ASK})
    run = await queue.enqueue("email Bob")
    async with serving(worker):
        [action] = await waiting(queue, run)
        await asyncio.sleep(0.5)
        assert outbox.sent == 0
        await queue.decide(run.id, action.id, True, None)
        [done] = await finish(queue, run)
    assert (done.status, outbox.sent) == ("succeeded", 1)
    assert [a.status for a in await queue.list_actions(run.id)] == ["done"]
    log = await kinds(queue, run)
    assert log.index("approval_requested") < log.index("approved") < log.index("tool_started")


async def test_a_declined_send_never_happens(queue, settings, outbox):
    worker = make_worker(queue, settings, ["send"], [outbox.send], {"send": Access.ASK})
    run = await queue.enqueue("email Bob")
    async with serving(worker):
        [action] = await waiting(queue, run)
        await queue.decide(run.id, action.id, False, "wrong Bob")
        [done] = await finish(queue, run)
        with pytest.raises(NotPending):
            await queue.decide(run.id, action.id, True, None)
    assert (done.status, outbox.sent) == ("succeeded", 0)
    assert "wrong Bob" in (await replies(worker, run))[0]


async def test_each_of_several_sends_needs_its_own_yes(queue, settings, outbox):
    worker = make_worker(queue, settings, [["send", "send"]], [outbox.send], {"send": Access.ASK})
    run = await queue.enqueue("email both")
    async with serving(worker):
        first, second = await waiting(queue, run)
        await queue.decide(run.id, first.id, True, None)
        await asyncio.sleep(0.5)
        assert (await queue.get(run.id)).status == "waiting"
        await queue.decide(run.id, second.id, False, None)
        await finish(queue, run)
    assert outbox.sent == 1


async def test_a_failed_send_is_reported_and_not_retried(queue, settings, outbox):
    outbox.fails = True
    worker = make_worker(queue, settings, ["send"], [outbox.send], {"send": Access.ASK})
    run = await queue.enqueue("email Bob")
    async with serving(worker):
        [action] = await waiting(queue, run)
        await queue.decide(run.id, action.id, True, None)
        [done] = await finish(queue, run)
    assert (done.status, done.attempt, outbox.sent) == ("succeeded", 1, 1)
    assert "may have partly happened" in (await replies(worker, run))[0]


async def test_a_send_cut_off_by_a_crash_is_not_repeated(queue, settings, database_url, tmp_path):
    log_file = tmp_path / "steps.log"
    run = await queue.enqueue("email Bob")

    async def sending():
        return "second" in log_file.read_text()

    async def finished():
        return (await queue.get(run.id)).finished_at

    def kill(worker: subprocess.Popen):
        worker.kill()
        worker.wait()

    first = start_worker(log_file, "hang ask", database_url)
    try:
        [action] = await waiting(queue, run)
        await queue.decide(run.id, action.id, True, None)
        await until(sending)
    finally:
        kill(first)
    second = start_worker(log_file, "ask", database_url)
    try:
        await until(finished)
    finally:
        kill(second)
    assert (await queue.get(run.id)).status == "succeeded"
    assert log_file.read_text().split() == ["first", "second"]
    reader = make_worker(queue, settings, [], [], {})
    assert "Outcome unknown" in (await replies(reader, run))[1]


async def test_unlisted_tools_are_hidden_and_blocked(queue, settings, outbox):
    # "execute" and "task" are the harness's own shell and subagent tools.
    access = {name: rule for name, rule in ACCESS.items() if name != "write_file"}
    steps = ["execute", "task", "write_file", "made_up"]
    worker = make_worker(queue, settings, steps, make_tools(queue.pool), access)
    run = await queue.enqueue("break out")
    async with serving(worker):
        [done] = await finish(queue, run)
    assert done.status == "succeeded"
    assert await replies(worker, run) == ["This tool is not allowed."] * 4
    assert (await kinds(queue, run)).count("tool_blocked") == 4
    with pytest.raises(ValueError, match="send"):
        make_worker(queue, settings, [], [outbox.send], ACCESS)


async def test_the_model_is_offered_only_listed_tools(queue, settings):
    model = ScriptedModel()
    agent = build_agent(model, AsyncPostgresSaver(queue.pool), queue, make_tools(queue.pool))
    run = await queue.enqueue("hi")
    async with serving(Worker(queue, agent, settings)):
        await finish(queue, run)
    assert model.offered
    assert set(model.offered) <= set(ACCESS)


async def test_run_and_day_spend_caps(queue, settings):
    # The scripted model costs one dollar per call.
    tools = {"steps": ["ls"] * 10, "tools": [], "access": {"ls": Access.ALLOW}}
    settings = settings.model_copy(update={"max_run_usd": Decimal(3), "max_day_usd": Decimal(5)})
    async with serving(make_worker(queue, settings, **tools)):
        first = await queue.enqueue("a")
        [one] = await finish(queue, first)
        second = await queue.enqueue("b")
        two = await put_off(queue, second)
    assert (one.status, one.attempt, (await queue.spent(first.id))[0]) == ("failed", 1, 3)
    assert "its $3 limit" in one.error
    assert (two.attempt, (await queue.spent(second.id))[0]) == (0, 2)
    assert "daily" in two.error
    # It goes on when the next day begins.
    assert two.available_at == (await queue.spent(second.id))[2]
    assert two.available_at.astimezone(UTC).time() == time(0)


async def test_a_run_goes_on_after_the_daily_limit(queue, settings):
    tools = {"steps": ["ls"], "tools": [], "access": {"ls": Access.ALLOW}}
    low = settings.model_copy(update={"max_day_usd": Decimal(1)})
    run = await queue.enqueue("a")
    async with serving(make_worker(queue, low, **tools)):
        await put_off(queue, run)
        # Nothing else changes, so it stays there.
        await asyncio.sleep(0.3)
        assert (await kinds(queue, run)).count("started") == 1
    async with queue.pool.connection() as conn:
        # As if this had been yesterday.
        await conn.execute("update run_events set created_at = created_at - interval '1 day'")
        await conn.execute("update runs set available_at = now()")
    async with serving(make_worker(queue, low, **tools)):
        [done] = await finish(queue, run)
    # The first step was not repeated.
    assert (done.status, done.attempt, done.error) == ("succeeded", 1, None)
    assert (await kinds(queue, run)).count("model_call") == 2


async def test_a_higher_limit_lets_waiting_runs_go_on_at_once(queue, settings):
    none = settings.model_copy(update={"max_day_usd": Decimal("0.5")})
    await queue.log((await queue.enqueue("before")).id, "model_call", Decimal(1))
    run = await queue.enqueue("a")
    async with serving(make_worker(queue, none, [], [], {})):
        await put_off(queue, run)
    async with serving(make_worker(queue, settings, [], [], {})):
        [done] = await finish(queue, run)
    assert done.status == "succeeded"


async def test_a_run_waits_for_the_limit_only_so_many_nights(queue, settings):
    none = settings.model_copy(update={"max_day_usd": Decimal("0.5")})
    run = await queue.enqueue("a")
    await queue.log(run.id, "model_call", Decimal(1))
    for night in range(MAX_NIGHTS):
        async with serving(make_worker(queue, none, [], [], {})):
            await put_off(queue, run)
        assert await queue.days_put_off(run.id) == night
        async with queue.pool.connection() as conn:
            await conn.execute(
                "update run_events set created_at = created_at - interval '1 day' "
                "where kind = 'limit_reached'"
            )
            await conn.execute("update runs set available_at = now()")
    async with serving(make_worker(queue, none, [], [], {})):
        [done] = await finish(queue, run)
    assert done.status == "failed" and done.error.startswith("DayLimitReached: ")


async def test_a_live_run_stops_on_command_and_the_thread_goes_on(queue, settings):
    started = asyncio.Event()

    @tool
    async def wait() -> str:
        """Never returns."""
        started.set()
        await asyncio.sleep(600)
        return "ok"

    worker = make_worker(queue, settings, ["wait"], [wait], {"wait": Access.ALLOW})
    run = await queue.enqueue("long job")
    async with serving(worker):
        await asyncio.wait_for(started.wait(), 10)
        assert (await queue.stop(run.id)).stop_requested
        async with asyncio.timeout(5):
            [done] = await finish(queue, run)
        plain = build_agent(ScriptedModel(), AsyncPostgresSaver(queue.pool), queue, [])
        worker.agents["assistant"] = plain
        [after] = await finish(queue, await queue.enqueue("still there?", run.thread_id))
    assert done.status == "stopped"
    assert (after.status, after.output) == ("succeeded", "answer 2: still there?")


async def test_stopping_a_waiting_run_withdraws_its_actions(queue, settings, outbox):
    worker = make_worker(queue, settings, ["send"], [outbox.send], {"send": Access.ASK})
    run = await queue.enqueue("email Bob")
    async with serving(worker):
        [action] = await waiting(queue, run)
        assert (await queue.stop(run.id)).status == "stopped"
        with pytest.raises(NotPending):
            await queue.decide(run.id, action.id, True, None)
    assert (await queue.list_actions(run.id))[0].status == "cancelled"
    assert outbox.sent == 0


async def test_a_run_whose_worker_died_can_still_be_stopped(queue):
    run = await queue.enqueue("x")
    await queue.claim(0.01, 5)
    await queue.stop(run.id)
    await asyncio.sleep(0.05)
    assert await queue.claim(30, 5) is None
    assert (await queue.get(run.id)).status == "stopped"


async def test_nothing_approved_starts_after_a_stop(queue):
    run = await queue.enqueue("x")
    await queue.claim(30, 5)
    action = await queue.propose_action(run.id, "call-1", "send", {})
    await queue.decide(run.id, action.id, True, None)
    await queue.stop(run.id)
    assert not await queue.begin_action(action)


async def test_a_decision_made_before_the_run_parks_is_not_lost(queue):
    await queue.enqueue("x")
    run = await queue.claim(30, 5)
    action = await queue.propose_action(run.id, "call-1", "send", {})
    await queue.decide(run.id, action.id, True, None)
    await queue.wait(run)
    assert (await queue.get(run.id)).status == "queued"


def test_cost_counts_cached_tokens_at_their_own_price():
    usage = {
        "input_tokens": 4_000_000,
        "output_tokens": 1_000_000,
        "input_token_details": {
            "cache_read": 1_000_000,
            "cache_creation": 0,
            "ephemeral_5m_input_tokens": 1_000_000,
            "ephemeral_1h_input_tokens": 1_000_000,
        },
    }
    price = KNOWN_PRICES["anthropic:claude-opus-5-6"]
    assert cost_of(usage, price) == Decimal("37.20")  # 4 + 0.20 + 5 + 8 + 20


def test_a_model_without_a_price_is_refused(database_url):
    with pytest.raises(ValueError, match="LOOP_PRICES"):
        Settings(database_url=database_url, model="other:model").price()


async def test_silence_counts_as_a_no(queue, settings, outbox):
    worker = make_worker(queue, settings, ["send"], [outbox.send], {"send": Access.ASK})
    run = await queue.enqueue("go")
    async with serving(worker):
        [action] = await waiting(queue, run)
        assert await queue.expire_actions(1) == 0
        assert await queue.expire_actions(0) == 1
        [done] = await finish(queue, run)
        with pytest.raises(NotPending):
            await queue.decide(run.id, action.id, True)
    [action] = await queue.list_actions(run.id)
    assert (done.status, action.status, action.decided_by) == ("succeeded", "expired", None)
    assert outbox.sent == 0


async def settled(queue, run):
    """The run once it is over, or waits for tomorrow."""

    async def check():
        current = await queue.get(run.id)
        return (current.finished_at or current.available_at > datetime.now(UTC)) and current

    return await until(check, 15)


async def test_nobody_uses_up_the_whole_day(queue, settings):
    limits = {"max_person_day_usd": Decimal(1), "max_outside_day_usd": Decimal(1)}
    settings = settings.model_copy(update=limits)
    worker = make_worker(queue, settings, [], [], {})
    worker.agents["email"] = worker.agents["assistant"]
    runs = []
    async with serving(worker):
        for person, agent in (("a@x.test", "email"), ("b@x.test", "email"), ("a@x.test", None)):
            run = await queue.enqueue("x", requested_by=person, agent=agent or "assistant")
            runs.append(await settled(queue, run))
        for person in ("a@x.test", "b@x.test", None, None):
            run = await queue.enqueue("x", requested_by=person)
            runs.append(await settled(queue, run))
    # Emails share one part, each person has another, and the API without a person has none.
    waits = [run.status == "queued" for run in runs]
    assert waits == [False, True, False, True, False, False, False]
    assert "Emails and new pull requests" in runs[1].error and "a@x.test" in runs[3].error
