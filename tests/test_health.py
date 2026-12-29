"""The numbers on the health page, against runs whose times and costs are known."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from pages import data, payload, words
from test_asking import asker, make_agent, one_at_a_time  # noqa: F401
from test_asking import make_worker as with_agents
from test_custom import sql
from test_gmail import CLIENT
from test_ui import ALICE, BOB, as_admin, browser, enter, google  # noqa: F401
from test_worker import finish, serving

from loop_server.config import UiSettings
from loop_server.db import log_event
from loop_server.health import ITS_UPKEEP, Watch, nice
from loop_server.memory import DREAMER
from loop_server.traces import Clock, worked
from loop_server.tuning import Tuning
from loop_server.visits import Visitor

UTC_ZONE = ZoneInfo("UTC")
ADMIN, MEMBER = Visitor(ALICE, UTC_ZONE, True), Visitor(BOB, UTC_ZONE, False)


@pytest.fixture
def watch(queue, database_url):
    return Watch(queue.pool, UiSettings(database_url=database_url, **CLIENT))


async def ran(queue, *events, status="succeeded", ago=timedelta(), error=None, **options):
    """A run that began `ago`, with events as (seconds after that, kind, detail)."""
    # Never on another day than the test means.
    now = max(datetime.now(UTC), datetime.now(UTC).replace(hour=0, minute=2))
    run = await queue.enqueue("hello", **{"requested_by": BOB, **options})
    begin = now - timedelta(seconds=60) - ago
    async with queue.pool.connection() as conn:
        for after, kind, detail in events:
            cost = detail.pop("cost", None)
            await log_event(conn, run.id, kind, cost, **detail)
            await conn.execute(
                "update run_events set created_at = %s where id = (select max(id) from run_events)",
                (begin + timedelta(seconds=after),),
            )
        ended = begin + timedelta(seconds=events[-1][0] if events else 0)
        is_over = status in ("succeeded", "failed", "stopped")
        await conn.execute(
            "update runs set created_at = %s, status = %s, error = %s, finished_at = %s "
            "where id = %s",
            (begin, status, error, ended if is_over else None, run.id),
        )
    return run


def took(seconds, end="succeeded", cost=None):
    spent = [(seconds, "model_call", {"cost": cost})] if cost else []
    return [(0, "started", {}), *spent, (seconds, end, {})]


def of(health, name):
    return next(row for row in health.agents if row.name == name)


async def test_the_numbers(queue, watch):
    for seconds in (2, 4, 30):
        await ran(queue, *took(seconds, cost=0.5))
    await ran(queue, *took(5, "failed"), status="failed", error="Oops: no", requested_by=ALICE)
    await ran(queue, *took(1), status="stopped", ago=timedelta(days=1))
    await ran(queue, *took(1, cost=2), ago=timedelta(days=6))
    await ran(queue, *took(1, cost=4), ago=timedelta(days=7))
    await ran(queue, *took(3, cost=1), agent=DREAMER)

    week = await watch.look(ADMIN)
    assert (week.runs, week.failed, week.cost) == (7, 1, 4.5)
    today, before = week.days[-1], week.days[-2]
    assert (today.done, today.failed, today.other, today.cost) == (4, 1, 0, 2.5)
    assert (before.done, before.other, week.days[0].cost) == (0, 1, 2)
    loop = of(week, "loop")
    assert (loop.runs, loop.failed, loop.typical, loop.cost) == (6, 1, 4, 3.5)
    assert 20 < loop.slow <= 30
    assert (week.agents[-1].name, week.agents[-1].cost) == (ITS_UPKEEP, 1)
    assert (await watch.look(ADMIN, 1)).runs == 5
    assert (await watch.look(ADMIN, 30)).cost == 8.5
    assert (await watch.look(ADMIN, 7, ITS_UPKEEP)).cost == 1

    # Only their own, without what loop did for itself, and without the limit of everyone.
    own = await watch.look(MEMBER)
    assert (own.runs, own.failed, own.cost, own.day_limit) == (5, 0, 3.5, None)
    assert [row.name for row in own.agents] == ["loop"] and not own.alerts

    empty = await watch.look(Visitor("new@acme.test", UTC_ZONE, False))
    assert (empty.runs, empty.agents, empty.tools, empty.alerts) == (0, [], [], [])


async def test_times_are_counted_as_for_a_conversation(queue, watch):
    events = [
        *((0, "started", {}), (4, "waiting", {}), (3600, "approved", {}), (3610, "started", {})),
        *((3612, "model_call", {}), (3700, "started", {}), (3705, "succeeded", {})),
        # What comes afterwards, when nothing works on it.
        (3800, "slack_refused", {}),
    ]
    run = await ran(queue, *events, ago=timedelta(hours=2))
    logged = [vars(event) for event in await queue.list_events(run.id)]
    assert Clock(worked(logged)).total == 11
    found = of(await watch.look(ADMIN), "loop")
    assert (found.typical, found.slow) == (11, 11)


async def test_an_agent_that_loop_asked_counts_too(queue, one_at_a_time, watch):  # noqa: F811
    await make_agent(queue, "handbook")
    run = await queue.enqueue("How many days?", requested_by=BOB)
    async with serving(with_agents(queue, one_at_a_time, asker(), asker())):
        await finish(queue, run)
    found = await watch.look(MEMBER)
    assert {row.name for row in found.agents} == {"loop", "handbook"}
    assert (await watch.look(MEMBER, agent="handbook")).runs == of(found, "handbook").runs


async def test_what_needs_a_look(queue, watch):
    # Failed, but it works again.
    await ran(queue, *took(1, "failed"), status="failed", ago=timedelta(minutes=5), agent="one")
    await ran(queue, *took(1), agent="one")
    for minutes in (4, 2):
        ago = timedelta(minutes=minutes)
        last = await ran(
            queue,
            *took(1, "failed"),
            status="failed",
            error=f"GmailError: {minutes} <b>",
            ago=ago,
            agent="two",
        )
    waits = await ran(queue, (0, "started", {}), (1, "waiting", {}), status="waiting")
    await queue.propose_action(waits.id, "c", "loom__apply_change", {})
    await sql(queue, "update actions set created_at = now() - interval '5 hours'")
    # One that no worker took, one that waits for the one before it, and one for tomorrow.
    old = await queue.enqueue("stuck", requested_by=BOB)
    await queue.enqueue("next", old.thread_id, requested_by=BOB)
    await sql(
        queue, "update runs set available_at = now() - interval '1 hour' where id = %s", old.id
    )
    put_off = await queue.enqueue("limit", requested_by=BOB)
    await queue.log(put_off.id, "limit_reached")
    await sql(
        queue, "update runs set available_at = now() + interval '9 hours' where id = %s", put_off.id
    )
    await make_agent(queue, "watcher")
    await sql(queue, "update custom_agents set trouble = 'GitHub is not connected.'")

    found = await watch.look(ADMIN)
    told = {alert.title: alert for alert in found.alerts}
    assert len(told) == len(found.alerts) == 5
    failed = told["Failed"]
    assert failed.agent == "two" and "2 times in a row" in failed.text and "2 <b>" in failed.text
    assert failed.link == f"/conversations/{last.thread_id}?run={last.id}"
    assert (told["Not working"].agent, told["Not working"].text) == (
        "watcher",
        "GitHub is not connected.",
    )
    assert told["Not begun"].text.startswith("1 run has waited")
    assert told["Limit reached"].text.startswith("1 run waits")
    text = told["Waiting for a yes"].text
    assert "5 hours for bob@acme.test: Apply change, in loom" in text and "in 3 days" in text
    assert found.waiting == 1 and 17_990 < found.longest_wait < 18_100
    # The agent of someone else is theirs to repair.
    assert "Not working" not in {alert.title for alert in (await watch.look(MEMBER)).alerts}
    only = await watch.look(ADMIN, agent="two")
    assert [alert.title for alert in only.alerts] == ["Failed"]


async def test_the_daily_limit(queue, watch):
    await ran(queue, *took(1, cost=1))
    found = await watch.look(ADMIN)
    # Far below, a line would make every day look the same.
    assert (found.day_limit, found.draws_limit, found.most_cost) == (10, False, 1)
    await Tuning(queue.pool).set_limits({"max_day_usd": 1.2}, ALICE)
    found = await watch.look(ADMIN)
    assert (found.day_limit, found.draws_limit) == (1.2, True) and found.most_cost > 1.2
    assert found.alerts[0].title == "Near the limit"
    assert (await watch.look(ADMIN, agent="loop")).day_limit is None


async def test_tools_that_fail_or_are_slow(queue, watch):
    def used(tool, seconds, kind, call="c", **detail):
        return [
            (0, "started", {}),
            (1, "tool_started", {"tool": tool, "call": call}),
            (1 + seconds, kind, {"tool": tool, "call": call, **detail}),
            (59, "succeeded", {}),
        ]

    await ran(queue, *used("loom__find", 2, "tool_finished", result="ok"))
    await ran(queue, *used("loom__find", 4, "tool_failed", error="E: <i>gone"))
    await ran(queue, *used("run_python", 30, "tool_finished", result="ok"))
    await ran(queue, *used("remember", 1, "tool_finished", result="ok"))
    await ran(queue, *used("ask_agent", 50, "tool_failed", error="x"))
    find, python = (await watch.look(ADMIN)).tools
    assert (find.name, find.runs, find.failed, find.typical) == ("Find, in loom", 2, 1, 3)
    assert find.problem == "E: <i>gone"
    assert (python.name, python.failed, python.typical, python.at) == ("Run Python", 0, 30, None)


async def test_the_page(queue, browser):  # noqa: F811
    await ran(queue, *took(2, cost=0.5))
    await ran(queue, *took(2, "failed"), status="failed", error="<b>no</b>", requested_by=ALICE)
    await enter(browser, queue, BOB)
    page = await browser.get("/health")
    assert page.status_code == 200 and not payload(page)["visitor"]["is_admin"]
    assert "<b>no" not in words(page) and ITS_UPKEEP not in words(page)
    await as_admin(browser, queue)
    page = await browser.get("/health")
    assert "<b>no" in words(page) and "<b>no" not in page.text
    shown = data(page)
    assert (shown["runs"], shown["failed"], shown["day_limit"]) == (2, 1, "$10.00")
    assert len(shown["chart"]) == 7 and shown["chart"][-1]["done"] == 1
    for query in ("?days=30", "?days=1", "?days=x", "?agent=nobody", "?agent=loop&days=30"):
        assert (await browser.get(f"/health{query}")).status_code == 200
    assert len(data(await browser.get("/health?days=1"))["chart"]) == 1
    browser.cookies.clear()
    assert (await browser.get("/health")).status_code == 401


def test_the_top_of_a_chart():
    assert [nice(n) for n in (0, 0.03, 1, 7, 11, 43, 99, 101)] == [1, 0.03, 1, 8, 12, 50, 100, 120]
