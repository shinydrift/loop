"""Work items: jobs that stay open over many runs, until a person agrees that they are done."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from scripted import ScriptedModel
from test_agent_pages import ADMIN, ANN, BOB, CAROL, agents, enter, make  # noqa: F401
from test_custom import sql
from test_knowledge import known  # noqa: F401
from test_personal import asked, in_slack
from test_toolbox import make_worker
from test_worker import finish, serving

from loop_server.custom import Refused
from loop_server.db import note_outside_text
from loop_server.retention import delete_old
from loop_server.work import MOST_SHOWN, Work, _moment

GOAL = "Get an answer to the customer of ticket t3"
NEEDS = ["The customer has the answer", "The ticket is resolved"]
TICKET = {
    "objective": GOAL,
    "done_when": NEEDS,
    "about_kind": "SupportTicket",
    "about_id": "t3",
}
BOTH = ["work_items", "close_work_items"]


@pytest.fixture
def work(queue):
    return Work(queue.pool)


async def by(queue, work, person=CAROL, agent="assistant", call="c1"):
    run = await in_slack(queue, person, "hi", agent=agent)
    # No worker should take it as well.
    await sql(
        queue, "update runs set status = 'stopped', finished_at = now() where id = %s", run.id
    )
    return await work.by(run.id, call)


async def opened(queue, work, person=CAROL, agent="assistant", about=("ticket", "t3"), **more):
    return await work.open(await by(queue, work, person, agent), GOAL, NEEDS, about, **more)


def script(tool, args):
    return ScriptedModel(steps=[tool], args_of={tool: args})


async def say(queue, settings, tool, args, thread=None, agent="assistant", person=CAROL):
    """One message, for which the agent makes this call. A new worker for each, as after a
    restart."""
    async with serving(make_worker(queue, settings, script(tool, args))):
        run = await in_slack(queue, person, "please", thread=thread, agent=agent)
        [run] = await finish(queue, run)
    assert run.status == "succeeded", run.error
    return run, await result(queue, run)


async def result(queue, run):
    cur = await sql(
        queue,
        "select detail from run_events where run_id = %s and kind in "
        "('tool_finished', 'tool_failed', 'tool_refused') order by id desc limit 1",
        run.id,
    )
    detail = (await cur.fetchone())["detail"]
    return detail.get("result") or detail["reason"]


async def test_one_job_over_several_conversations(queue, settings, work, agents):  # noqa: F811
    desk = await make(queue, agents, name="support-desk", tools=BOTH)
    # What the fixture asked would do the same.
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")
    first, said = await say(queue, settings, "open_work_item", TICKET, agent=desk.key)
    assert said.startswith("Opened as #")
    [item] = await work.seen(CAROL, False)
    assert (item.owner, item.agent, item.state) == (CAROL, "support-desk", "open")
    assert item.about == "support ticket t3"

    # The same job in other words, from another conversation.
    again = {**TICKET, "objective": "Answer t3", "about_kind": "support_ticket", "about_id": "T3"}
    second, said = await say(queue, settings, "open_work_item", again, agent=desk.key)
    assert "open already" in said and GOAL in said and NEEDS[0] in said
    note = {"number": item.number, "note": "Asked the warehouse.", "waiting_for": "the warehouse"}
    third, said = await say(queue, settings, "update_work_item", note, agent=desk.key)
    assert said == f"Saved in #{item.number}."

    [item] = await work.seen(CAROL, False)
    assert (item.state, item.waiting_for) == ("waiting", "the warehouse")
    _, history = await work.read(CAROL, False, item.number)
    assert [(one.kind, one.text) for one in history] == [
        ("opened", ""),
        ("asked_again", "Answer t3"),
        ("noted", "Asked the warehouse."),
    ]
    assert [one.turn for one in history] == [first.id, second.id, third.id]
    assert {one.agent for one in history} == {"support-desk"}

    # loop itself finds it too.
    _, said = await say(queue, settings, "find_work_items", {"number": item.number})
    assert "worked on by support-desk" in said and "Asked the warehouse." in said


async def test_only_a_person_closes_one(queue, settings, work):
    item, _ = await opened(queue, work)
    args = {"number": item.number, "outcome": "done", "how_we_know": "Trust me.\nIt is\ndone."}
    async with serving(make_worker(queue, settings, script("close_work_item", args))):
        for approve in (False, True):
            run = await in_slack(queue, CAROL, "close it")
            action = await asked(queue, run)
            text = action.preview["text"]
            assert GOAL in text and all(need in text for need in NEEDS)
            assert '"Trust me. It is done."' in text and "not checked" in text
            assert (await work.seen(CAROL, False))[0].state == "open"
            await queue.decide(run.id, action.id, approve, decided_by=CAROL)
            await finish(queue, run)
            assert bool(await work.seen(CAROL, False)) is not approve
        [closed] = await work.seen(CAROL, False, closed=True)
        assert closed.state == "done" and closed.closed_at
        _, history = await work.read(CAROL, False, item.number)
        assert (history[-1].kind, history[-1].person) == ("done", CAROL)

        # Nobody is asked about what cannot be closed.
        run = await in_slack(queue, CAROL, "again")
        await finish(queue, run)
        assert "closed already" in await result(queue, run)
        assert await queue.list_actions(run.id) == []
    _, said = await say(
        queue, settings, "update_work_item", {"number": item.number, "note": "One more thing."}
    )
    assert "is closed" in said
    # The same job can come up again.
    assert (await opened(queue, work))[1]


async def test_who_reaches_which(queue, work, agents):  # noqa: F811
    desk = await make(queue, agents, name="desk", tools=BOTH)
    other = await make(queue, agents, name="other", tools=BOTH)
    of_desk, _ = await opened(queue, work, agent=desk.key)
    of_loop, _ = await opened(queue, work, about=("ticket", "t4"))
    # Another agent, and the same agent for somebody else, have their own.
    for person, key in ((CAROL, other.key), (BOB, desk.key), (ANN, "assistant")):
        someone = await by(queue, work, person, key)
        for number in (of_desk.number, of_loop.number, 0, -1, 2**70):
            with pytest.raises(Refused, match="no work item"):
                await work.item(someone, number)
            with pytest.raises(Refused, match="no work item"):
                await work.update(someone, number, "x")
        assert await work.find(someone) == []
        assert await work.read(person, False, of_desk.number) is None or person == CAROL
        item, is_new = await work.open(someone, GOAL, NEEDS, ("ticket", "t3"))
        assert is_new and item.id != of_desk.id
    assert await work.find(await by(queue, work, agent=desk.key)) == [of_desk]
    # loop joins what an agent has open for the same person.
    joined, is_new = await opened(queue, work, about=("ticket", "t3"))
    assert not is_new and joined.owner == CAROL
    assert {one.owner for one in await work.seen(CAROL, False)} == {CAROL}
    assert {one.owner for one in await work.seen(ADMIN, True)} == {CAROL, BOB, ANN}


async def test_two_requests_at_the_same_moment(queue, work):
    callers = [await by(queue, work) for _ in range(8)]
    found = await asyncio.gather(*(work.open(one, GOAL, NEEDS, None) for one in callers))
    assert len({item.id for item, _ in found}) == 1
    assert sum(is_new for _, is_new in found) == 1


async def test_a_call_that_is_repeated_counts_once(queue, work):
    caller = await by(queue, work)
    first, second = [await work.open(caller, GOAL, NEEDS, None) for _ in range(2)]
    assert first[0].id == second[0].id and first[1] and second[1]
    run = caller.run_id
    for note in ("Called.", "Called.", "Called again."):
        await work.update(await work.by(run, "c2", note), first[0].number, note)
    _, history = await work.read(CAROL, False, first[0].number)
    # A model can use the id of a call twice, for something else.
    assert [one.text for one in history] == ["", "Called.", "Called again."]


async def test_what_strangers_wrote_stays_marked(queue, settings, work):
    writer = await by(queue, work)
    async with queue.pool.connection() as conn:
        await note_outside_text(conn, writer.run_id, "documents")
    item, _ = await work.open(writer, GOAL, NEEDS, None)
    assert (await work.item(writer, item.number)).outside_text
    clean, _ = await opened(queue, work, about=("ticket", "t9"))
    for number, is_outside in ((clean.number, False), (item.number, True), (None, True)):
        run, _ = await say(queue, settings, "find_work_items", {"number": number})
        assert run.outside_text is is_outside
        # What it read is for this person alone.
        cur = await sql(queue, "select private_to from threads where id = %s", run.thread_id)
        assert (await cur.fetchone())["private_to"] == CAROL


async def test_what_is_refused(queue, work):
    caller = await by(queue, work)
    for goal, needs in ((" ", NEEDS), ("x" * 301, NEEDS), (GOAL, []), (GOAL, ["x"] * 11)):
        with pytest.raises(Refused):
            await work.open(caller, goal, needs)
    for due in ("2020-01-01", "soon", "9999-12-31T23:59:59-23:00"):
        with pytest.raises(Refused):
            _moment(due, "UTC")
    with pytest.raises(Refused, match="timezone"):
        _moment("2099-01-01", "Mars/Base")
    assert _moment("2099-01-31", "Asia/Kolkata") == datetime(2099, 1, 31, 18, 29, tzinfo=UTC)
    assert _moment(None, "UTC") is None


async def test_a_run_without_a_person_has_none(queue, settings):
    model = script("open_work_item", TICKET)
    async with serving(make_worker(queue, settings, model)):
        run = await queue.enqueue("track it")
        await finish(queue, run)
    assert "Nobody's access" in await result(queue, run)


async def test_long_lists_are_cut(queue, settings, work):
    for number in range(MOST_SHOWN + 1):
        await opened(queue, work, about=("ticket", str(number)))
    run = await in_slack(queue, CAROL, "what is open?")
    async with serving(make_worker(queue, settings, ScriptedModel(steps=["find_work_items"]))):
        await finish(queue, run)
    assert len(await work.find(await by(queue, work))) == MOST_SHOWN + 1
    assert len(await work.seen(CAROL, False)) == MOST_SHOWN + 1


async def test_closed_ones_are_deleted_in_time(queue, work):
    closed, _ = await opened(queue, work)
    still_open, _ = await opened(queue, work, about=("ticket", "t4"))
    await work.decide(CAROL, False, closed.number, "dropped", "")
    await sql(queue, "update work_items set created_at = now() - interval '99 days'")
    await sql(
        queue,
        "update work_items set closed_at = now() - interval '99 days' where closed_at is not null",
    )
    await delete_old(queue.pool, 100)
    assert await work.read(CAROL, False, closed.number)
    await delete_old(queue.pool, 90)
    assert await work.read(CAROL, False, closed.number) is None
    assert await work.read(CAROL, False, still_open.number)


async def test_the_pages(queue, enter, work):  # noqa: F811
    now = datetime.now(UTC)
    later, _ = await opened(queue, work, about=("ticket", "t4"), due_at=now + timedelta(days=2))
    late, _ = await opened(queue, work, due_at=now - timedelta(hours=1))
    theirs, _ = await opened(queue, work, person=BOB)
    carol = await enter(CAROL)
    await carol.get("/work")
    shown = carol.data["items"]
    assert [one["number"] for one in shown] == [late.number, later.number]
    assert [one["is_overdue"] for one in shown] == [True, False]
    for path in (theirs.number, 10**17, 10**30, "x", "-1"):
        await carol.get(f"/work/{path}")
        assert carol.page.status_code == 404 and BOB not in carol.page.text

    path = f"/work/{late.number}"
    await carol.get(path)
    assert carol.data["done_when"] == NEEDS and carol.data["agent"] == "loop"
    assert carol.data["history"][0]["link"].startswith("/conversations/")
    await carol.send(path, do="done", text="She wrote back.")
    await carol.get(path)
    assert (carol.data["state"], carol.data["is_overdue"]) == ("done", False)
    assert carol.data["history"][0] | {"at": ""} == {
        "what": "Closed as done",
        "at": "",
        "by": CAROL,
        "text": "She wrote back.",
        "waiting_for": None,
        "link": None,
    }
    await carol.get("/work?show=closed")
    assert [one["number"] for one in carol.data["items"]] == [late.number]
    # Not twice, and not while the same job is open again.
    assert "in the meantime" in await carol.send(path, do="done")
    again, _ = await opened(queue, work)
    await carol.get("/work")
    assert f"#{again.number} is open" in await carol.send(path, do="reopen")
    await carol.get("/work")
    await carol.send(f"/work/{again.number}", do="dropped")
    await carol.get("/work")
    await carol.send(path, do="reopen")
    assert (await work.read(CAROL, False, late.number))[0].state == "open"

    await carol.get("/work")
    await carol.send(f"/work/{theirs.number}", do="done")
    assert carol.page.status_code == 400
    admin = await enter(ADMIN)
    await admin.get("/work")
    assert {one["owner"] for one in admin.data["items"]} == {CAROL, BOB}
    await admin.send(f"/work/{theirs.number}", do="dropped", text="Bob left.")
    item, history = await work.read(BOB, False, theirs.number)
    assert item.state == "dropped" and history[-1].person == ADMIN
