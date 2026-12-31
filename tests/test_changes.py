"""Work items that wake when their record changes in Loom, with a stand-in for Loom's feed."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
import uvicorn
from mcp.server import Extension, MCPServer
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS, PaginatedRequestParams
from test_agent_pages import BOB, CAROL
from test_custom import sql
from test_loom import FakeLoom
from test_personal import in_slack
from test_work import opened, woken

from loop_server.changes import EVENT, LIST, POLL, Changes, Listed, Polled, PollParams, type_of
from loop_server.loom import Loom, Unavailable
from loop_server.work import Work, _whole

TICKET = ("SupportTicket", "t3")
OUTSIDE = "Another program wrote it to the table, and Loom cannot tell which."


class Feed(FakeLoom):
    """A list of events, in which a cursor is a position."""

    def __init__(self, folder):
        super().__init__(folder)
        self.events, self.asked, self.lost, self.hidden_from = [], [], False, None

    async def on_list(self, _context, _params: PaginatedRequestParams) -> Listed:
        types = {"enum": ["Customer", "SupportTicket"]}
        return Listed(
            events=[{"name": EVENT, "inputSchema": {"properties": {"objectType": types}}}]
        )

    async def on_poll(self, context, params: PollParams) -> Polled:
        person, about = self.who(context.request), params.arguments
        self.asked.append((person, about["objectType"], about["keys"]))
        if any(not key.startswith("t") for key in about["keys"]):
            raise MCPError(INVALID_PARAMS, "not a key")
        if params.cursor is None or self.lost:
            return Polled(events=[], cursor=str(len(self.events)), truncated=self.lost)
        # One at a time, so that there is more to ask for.
        at = int(params.cursor)
        new = [
            one
            for one in self.events[at : at + 1]
            if one["data"]["key"] in about["keys"] and person != self.hidden_from
        ]
        now = min(at + 1, len(self.events))
        return Polled(events=new, cursor=str(now), has_more=now < len(self.events))

    def happened(self, key="t3", change="changed", names=("status",), edit=None, age=60, **source):
        source = {"kind": "action", "editId": edit, **source} if edit else source
        source = source or {"kind": "outside"}
        data = {"objectType": "SupportTicket", "key": key, "change": change, "source": source}
        self.events.append(
            {
                "eventId": f"e{len(self.events)}",
                "name": EVENT,
                "timestamp": (datetime.now(UTC) - timedelta(seconds=age)).isoformat(),
                "data": {**data, "properties": list(names)},
            }
        )


class Events(Extension):
    identifier = "io.modelcontextprotocol/events"

    def __init__(self, fake):
        self.fake = fake

    def methods(self):
        return [LIST.server_binding(self.fake.on_list), POLL.server_binding(self.fake.on_poll)]


async def serve(server):
    running = uvicorn.Server(
        uvicorn.Config(server.streamable_http_app(), port=0, log_level="error")
    )
    task = asyncio.create_task(running.serve())
    while not running.started:
        await asyncio.sleep(0.02)
    url = f"http://127.0.0.1:{running.servers[0].sockets[0].getsockname()[1]}/mcp"
    return running, task, url


@pytest_asyncio.fixture
async def feed(tmp_path):
    fake = Feed(tmp_path)
    running, task, fake.url = await serve(MCPServer("loom", extensions=[Events(fake)]))
    yield fake
    running.should_exit = True
    await task


@pytest.fixture
def work(queue):
    return Work(queue.pool)


@pytest.fixture
def changes(queue, feed):
    return Changes(queue.pool, Loom(feed.url, feed.key, []))


async def told(work, item):
    _, history = await work.read(item.owner, False, item.number)
    return [one.text for one in history if one.kind == "notice"]


async def test_a_change_wakes_the_item_once(queue, work, feed, changes):
    item, _ = await opened(queue, work, about=TICKET)
    await opened(queue, work, about=("pull request", "7"))
    feed.happened()
    await changes.look()  # What was before does not count.
    assert await told(work, item) == [] and not await work.fire_due()
    feed.happened(names=("status", "assignedTo"))
    feed.happened(key="t4")
    feed.happened(change="removed", names=())
    await changes.look()
    await changes.look()
    assert await told(work, item) == [
        f"Support ticket t3 changed in Loom: status, assigned to. {OUTSIDE}",
        f"Support ticket t3 is not in Loom any more, or its owner may not see it now. {OUTSIDE}",
    ]
    assert await work.fire_due() and not await work.fire_due()
    [run] = await woken(queue)
    assert run.requested_by == CAROL
    assert set(map(str, feed.asked)) == {str((CAROL, "SupportTicket", ["t3"]))}


async def test_everybody_hears_only_what_loom_shows_them(queue, work, feed, changes):
    mine, _ = await opened(queue, work, about=TICKET)
    theirs, _ = await opened(queue, work, person=BOB, about=TICKET)
    await changes.look()
    feed.hidden_from = CAROL
    feed.happened()
    await changes.look()
    assert (len(await told(work, mine)), len(await told(work, theirs))) == (0, 1)
    # Nobody asks for someone who left.
    await sql(queue, "insert into leavers (person) values (%s)", BOB)
    feed.asked.clear()
    await changes.look()
    assert {person for person, *_ in feed.asked} == {CAROL}


async def test_an_item_does_not_wake_from_its_own_change(queue, work, feed, changes):
    item, _ = await opened(queue, work, about=TICKET)
    [begun] = (await work.read(CAROL, False, item.number))[1]
    other, _ = await opened(queue, work, person=BOB, about=TICKET)
    await changes.look()
    # The agent has not heard yet that its change is made.
    feed.happened(edit="its-own", age=0)
    await changes.look()
    assert await told(work, item) == await told(work, other) == []
    await sql(
        queue,
        "insert into loom_edits select 'its-own', id from runs where thread_id = %s",
        begun.thread_id,
    )
    await changes.look()
    assert (len(await told(work, item)), len(await told(work, other))) == (0, 1)
    # A change that was made with another program that uses Loom counts.
    feed.happened(edit="elsewhere")
    await changes.look()
    assert (len(await told(work, item)), len(await told(work, other))) == (1, 2)


async def test_a_notice_says_who_did_it_and_why(queue, work, feed):
    changes = Changes(queue.pool, Loom(feed.url, feed.key, [], "https://loop.test"))
    mine, _ = await opened(queue, work, about=TICKET)
    theirs, _ = await opened(queue, work, person=BOB, about=TICKET)
    await changes.look()
    run = await in_slack(queue, CAROL, "close t3")
    await sql(queue, "insert into loom_edits values ('hers', %s)", run.id)
    said = {"by": f"loop#{CAROL}", "program": "loop", "reason": 'It works.\nSay "yes"'}
    feed.happened(edit="hers", **said)
    feed.happened(edit="nameless")
    feed.happened(edit="silent", by="loop#dan@acme.test")
    feed.happened(kind="load", loadId="l1", load="tickets", program="nightly")
    feed.happened(kind="several")
    await changes.look()
    start = "Support ticket t3 changed in Loom: status. "
    reason = 'The reason given: "It works.\\nSay \\"yes\\"".'
    place = f"https://loop.test/conversations/{run.thread_id}?run={run.id}"
    rest = [
        "Loom does not say who made it.",
        "dan@acme.test made it. No reason was given.",
        "It came with the data load tickets, which nightly ran.",
        "Several changes came together, so nobody can tell who made which.",
    ]
    hers = f"{CAROL}, the owner of this item, had it made in [another conversation]({place})."
    assert await told(work, mine) == [start + one for one in (f"{hers} {reason}", *rest)]
    # Nobody else is pointed to her conversation.
    his = f"{CAROL} made it. {reason}"
    assert await told(work, theirs) == [start + one for one in (his, *rest)]
    assert "notice from Loom: Support" in _whole(*await work.read(BOB, False, theirs.number))


async def test_loop_does_not_tell_what_loom_keeps_back(queue, work, feed, changes):
    theirs, _ = await opened(queue, work, person=BOB, about=TICKET)
    await changes.look()
    run = await in_slack(queue, CAROL, "close t3")
    await sql(queue, "insert into loom_edits values ('hers', %s)", run.id)
    feed.happened(edit="hers")
    await changes.look()
    [text] = await told(work, theirs)
    assert text.endswith("Loom does not say who made it.")


async def test_many_changed_properties_leave_room_for_the_rest(queue, work, feed, changes):
    item, _ = await opened(queue, work, about=TICKET)
    await changes.look()
    feed.happened(names=[f"{'long' * 30}{n}" for n in range(30)], edit="x", reason="r" * 300)
    await changes.look()
    [text] = await told(work, item)
    assert "30 properties" in text and "r" * 300 in text


async def test_what_could_have_been_missed(queue, work, feed, changes):
    item, _ = await opened(queue, work, about=TICKET)
    await changes.look()
    feed.happened()
    feed.lost = True
    await changes.look()
    [text] = await told(work, item)
    assert "may have changed" in text
    feed.lost = False
    await changes.look()
    assert len(await told(work, item)) == 1


async def test_something_that_is_no_key_does_not_hold_up_the_rest(queue, work, feed, changes):
    item, _ = await opened(queue, work, about=TICKET)
    await opened(queue, work, about=("SupportTicket", "the first one"))
    await changes.look()
    feed.happened()
    await changes.look()
    assert len(await told(work, item)) == 1


async def test_a_place_is_forgotten_with_its_last_item(queue, work, feed, changes):
    item, _ = await opened(queue, work, about=TICKET)
    await changes.look()
    await work.decide(CAROL, False, item.number, "done", "")
    await changes.look()
    feed.happened()
    again, _ = await opened(queue, work, about=TICKET)
    await changes.look()
    assert await told(work, again) == []


async def test_two_workers_tell_it_once(queue, work, feed, changes):
    item, _ = await opened(queue, work, about=TICKET)
    await changes.look()
    for _ in range(3):
        feed.happened()
    await asyncio.gather(changes.look(), changes.look())
    await changes.look()
    assert len(await told(work, item)) == 3


async def test_a_loom_without_the_feed_or_none_at_all(queue, work, feed, caplog):
    await opened(queue, work, about=TICKET)
    running, task, url = await serve(MCPServer("loom"))
    caplog.set_level("INFO", "loop_server.changes")
    nowhere = "http://127.0.0.1:9/mcp"
    for address, says in (
        (url, "does not say what changed"),
        (nowhere, "could not"),
    ):
        changes, stop = Changes(queue.pool, Loom(address, feed.key, [])), asyncio.Event()
        serving = asyncio.create_task(changes.serve(stop))
        async with asyncio.timeout(20):
            while says not in caplog.text:
                await asyncio.sleep(0.02)
        stop.set()
        await serving
    with pytest.raises(Unavailable):
        await Changes(queue.pool, Loom(nowhere, feed.key, [])).look()
    running.should_exit = True
    await task


def test_what_loom_calls_it():
    types = ["Order", "SupportTicket", "SalesOrder", "WebOrder"]
    assert type_of("support ticket", types) == type_of("ticket", types) == "SupportTicket"
    assert type_of("order", types) == "Order"
    assert type_of("order", types[2:]) is None and type_of("port ticket", types) is None
