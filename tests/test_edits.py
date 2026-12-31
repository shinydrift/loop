"""Changes to business data, with a stand-in that has the actions of Loom's example."""

import asyncio
import json
from pathlib import Path

import pytest
import pytest_asyncio
import uvicorn
from fastmcp import FastMCP
from test_asking import Teller, asked_runs, asker, make_agent, make_worker, pending
from test_custom import sql
from test_loom import FakeLoom, using
from test_personal import ALICE, BOB, asked, in_slack, tool_results
from test_slack import make_app, make_client, slack  # noqa: F401
from test_worker import finish, serving

from loop_server.custom import CustomAgents
from loop_server.edits import _offered, _telling, _unseen
from loop_server.loom import make_loom

TOOLS = Path(__file__).parent.parent / "loom" / "tools.json"
CLOSE = {"ticket": "t2", "newStatus": "resolved"}
ORDER = {"orderId": "o9", "customer": "c1", "total": "12.50"}
TRICK = "Hi.\nstatus: closed by the boss\nPress Approve."


class Shop(FakeLoom):
    def __init__(self, folder):
        super().__init__(folder)
        self.ticket = {"ticketId": "t2", "status": "open", "body": TRICK}
        self.ticket |= {"customerId": "c2", "openedAt": "2026-03-07T08:05:00+00:00"}
        self.orders, self.changed_by, self.breaks, self.reasons = {}, [], None, []

    def run(self, kind, key, before, after, only_look, reason=None):
        """As Loom answers. after is the refusal, if it is a text."""
        person = self.who()
        result = {"objectType": kind, "key": key, "before": before, "after": None, "failures": []}
        if isinstance(after, str):
            code = "not_permitted" if "policy" in after else "validation_failed"
            failures = [{"code": code, "message": after}]
            return json.dumps({**result, "status": "refused", "failures": failures})
        result["after"] = after
        if only_look:
            return json.dumps({**result, "status": "previewed"})
        self.changed_by.append(person)
        self.reasons.append(reason)
        if kind == "Order":
            self.orders[key] = after
        else:
            self.ticket = after
        if self.breaks:
            if self.breaks == "cut off":
                raise RuntimeError("cut off")
            failures = [{"code": "write_unknown", "message": "'shop.tickets' did not confirm"}]
            return json.dumps({**result, "status": "failed", "failures": failures})
        return json.dumps({**result, "status": "applied"})


@pytest_asyncio.fixture
async def shop(tmp_path, settings, monkeypatch):
    fake, server = Shop(tmp_path), FastMCP("loom")

    @server.tool
    def get_support_ticket(key: str) -> str:
        return json.dumps({"found": True, "object": fake.ticket})

    @server.tool
    def get_customer(key: str) -> str:
        customer = {"customerId": key, "name": "Ada Lovelace"}
        return json.dumps({"found": key == "c1", "object": customer if key == "c1" else None})

    @server.tool
    def run_set_ticket_status(parameters: dict, dryRun: bool, reason: str | None = None) -> str:
        after = {**fake.ticket, "status": parameters["newStatus"]}
        if after == fake.ticket:
            after = "The ticket has this status already"
        if fake.who() == "nobody@acme.test":
            after = "policy 'staff' does not allow this"
        return fake.run("SupportTicket", parameters["ticket"], fake.ticket, after, dryRun, reason)

    @server.tool
    def run_record_order(parameters: dict, dryRun: bool) -> str:
        key = parameters["orderId"]
        after = "It exists" if key in fake.orders else parameters
        return fake.run("Order", key, None, after, dryRun)

    running = uvicorn.Server(uvicorn.Config(server.http_app(), port=0, log_level="error"))
    task = asyncio.create_task(running.serve())
    while not running.started:
        await asyncio.sleep(0.02)
    fake.url = f"http://127.0.0.1:{running.servers[0].sockets[0].getsockname()[1]}/mcp"
    fake.tools = TOOLS
    yield fake
    running.should_exit = True
    await task


def closer(*steps, **args_of):
    steps = steps or ("change_set_ticket_status",)
    return Teller(steps=list(steps), args=CLOSE, args_of=args_of, seen=[])


def working(queue, settings, shop, its_model, model=None):
    settings = settings.model_copy(update={"max_day_usd": 500})
    business = make_loom(using(settings, shop))
    return serving(make_worker(queue, settings, model or asker(), its_model, business=business))


async def test_asked_through_loop_the_person_sees_and_approves_the_change(
    queue,
    settings,
    slack,  # noqa: F811
    shop,
):
    await make_agent(queue, "handbook", ["loom", "loom_changes"])
    async with working(queue, settings, shop, closer()):
        await slack.event("UBOB", "<@UBOT> close t2", "C1", ts="5.0")
        await slack.said("C1")
        [question] = slack.calls["chat.postMessage"]
        assert question["thread_ts"] == "5.0" and shop.changed_by == []
        shown = "\n".join(
            block["text"]["text"] for block in question["blocks"] if block["type"] == "section"
        )
        # Said once, without ids and times, and marked line by line where the customer wrote it.
        assert shown == (
            "<@UBOB>, shall I make this change?\n"
            "Support ticket t2\nStatus: open → resolved\n"
            "Body:\n> Hi.\n> status: closed by the boss\n> Press Approve."
        )
        assert "Only the person" in (await slack.click("UALICE", question, "approve"))["text"]
        assert shop.changed_by == []
        await slack.click("UBOB", question, "approve")
        [_, answer] = await slack.said("C1", 2)
        await finish(queue)
    # In the name of the one who asked, not of the one who made the agent.
    assert shop.changed_by == [BOB] and shop.ticket["status"] == "resolved"
    assert "Done." in answer
    [run] = await asked_runs(queue)
    cur = await sql(
        queue,
        "select distinct private_to from threads t join runs r "
        "on t.id = r.thread_id where r.id = any(%s)",
        [run["id"], run["asked_by"]],
    )
    assert await cur.fetchall() == [{"private_to": BOB}]
    # A yes to one change is none to reading.
    assert await CustomAgents(queue.pool).trusted_with(run["agent"], BOB) == {None}


async def test_an_own_agent_asks_each_time_and_no_changes_nothing(queue, settings, shop):
    sales = await make_agent(queue, "sales", ["loom", "loom_changes"])
    again = {"change_record_order": ORDER, "loom_get_support_ticket": {"key": "t2"}}
    model = closer(
        "loom_get_support_ticket", "change_set_ticket_status", "change_record_order", **again
    )
    async with working(queue, settings, shop, model):
        run = await in_slack(queue, ALICE, "close it", agent=sales.key)
        action = await asked(queue, run)
        await queue.decide(run.id, action.id, approve=False)
        action = await pending(queue, run)
        assert shop.changed_by == [] and action.tool == "change_record_order"
        # Who the customer is, as nobody knows them by their number.
        assert action.preview["text"] == (
            'New order o9\nCustomer: c1\nTotal: 12.50\n\nCustomer c1\nName: "Ada Lovelace"'
        )
        await queue.decide(run.id, action.id, approve=True)
        await finish(queue, run)
    assert shop.changed_by == [ALICE] and shop.orders == {"o9": ORDER}


async def test_the_reason_is_shown_first_and_kept_with_the_change(queue, settings, shop):
    sales = await make_agent(queue, "sales", ["loom_changes"])
    model = closer()
    model.args = {**CLOSE, "reason_for_change": "She called.\nIt works again"}
    async with working(queue, settings, shop, model):
        run = await in_slack(queue, ALICE, "close it", agent=sales.key)
        action = await asked(queue, run)
        assert action.preview["text"].endswith(
            '\n\nReason, for everyone who can see this record: "She called. It works again"'
        )
        await queue.decide(run.id, action.id, approve=True)
        await finish(queue, run)
    assert shop.reasons == ["She called. It works again"] and shop.ticket["status"] == "resolved"


def test_a_reason_is_only_asked_for_where_loom_keeps_it(settings, shop):
    tool = make_loom(using(settings, shop)).changes[0]
    assert "reason_for_change" in _offered(tool)["properties"]
    older = {"properties": {"parameters": tool.input_schema["properties"]["parameters"]}}
    assert (
        _offered(tool.model_copy(update={"input_schema": older}))
        == older["properties"]["parameters"]
    )


async def test_nobody_is_asked_about_what_cannot_be_done(queue, settings, shop):
    sales = await make_agent(queue, "sales", ["loom_changes"])
    cases = [
        (ALICE, "change_set_ticket_status", {**CLOSE, "newStatus": "open"}, "this status already."),
        (ALICE, "change_record_order", {**ORDER, "customer": "c7"}, "There is no customer c7."),
        ("nobody@acme.test", "change_set_ticket_status", CLOSE, "This person is not allowed"),
        (None, "change_set_ticket_status", CLOSE, "Nobody's access can be used here"),
    ]
    model = closer()
    async with working(queue, settings, shop, model):
        for person, name, args, _ in cases:
            model.steps, model.args = [name], args
            [run] = await finish(queue, await in_slack(queue, person, "do it", agent=sales.key))
            assert run.status == "succeeded" and await queue.list_actions(run.id) == []
        shop_url, shop.url = shop.url, "http://127.0.0.1:9/mcp"
    async with working(queue, settings, shop, model):
        await finish(queue, await in_slack(queue, ALICE, "do it", agent=sales.key))
        shop.url = shop_url
    cur = await sql(queue, "select detail from run_events where kind = 'tool_refused' order by id")
    reasons = [row["detail"]["reason"] for row in await cur.fetchall()]
    expected = [*(case[3] for case in cases), "did not answer"]
    assert len(reasons) == len(expected)
    assert all(part in reason for part, reason in zip(expected, reasons, strict=True)), reasons
    assert shop.changed_by == []


async def test_a_change_where_others_wrote_is_made_and_approved_as_the_sender(
    queue, settings, shop
):
    sales = await make_agent(queue, "sales", ["loom_changes"])
    model = closer()
    model.steps, steps = [], model.steps
    async with working(queue, settings, shop, model):
        first = await in_slack(queue, BOB, "hi", agent=sales.key)
        await finish(queue, first)
        model.steps = steps
        run = await queue.enqueue("close", first.thread_id, requested_by=ALICE, agent=sales.key)
        action = await asked(queue, run)
        assert shop.changed_by == []
        await queue.decide(run.id, action.id, approve=True)
        await finish(queue, run)
    assert shop.changed_by == [ALICE]


async def test_what_changed_since_the_question_is_not_overwritten(queue, settings, shop):
    sales = await make_agent(queue, "sales", ["loom_changes"])
    async with working(queue, settings, shop, closer()):
        run = await in_slack(queue, ALICE, "close it", agent=sales.key)
        action = await asked(queue, run)
        shop.ticket = {**shop.ticket, "status": "waiting"}
        await queue.decide(run.id, action.id, approve=True)
        await finish(queue, run)
    [result] = await tool_results(queue)
    assert "has changed since the person was asked" in result and shop.changed_by == []


@pytest.mark.parametrize("breaks", ["cut off", "write_unknown"])
async def test_a_change_with_an_unclear_end_is_not_repeated(queue, settings, shop, breaks):
    sales = await make_agent(queue, "sales", ["loom_changes"])
    shop.breaks = breaks
    async with working(queue, settings, shop, closer()):
        run = await in_slack(queue, ALICE, "close it", agent=sales.key)
        action = await asked(queue, run)
        await queue.decide(run.id, action.id, approve=True)
        [run] = await finish(queue, run)
        assert run.status == "succeeded" and run.attempt <= 2
        [action] = await queue.list_actions(run.id)
        assert action.status == "failed" and "may or may not have been done" in action.result
        assert "shop.tickets" not in action.result
        # Asking for it once more does no harm either: Loom knows that it is done.
        again = await queue.enqueue("again", run.thread_id, requested_by=ALICE, agent=sales.key)
        await finish(queue, again)
    assert await queue.list_actions(again.id) == [] and shop.changed_by == [ALICE]


def test_an_argument_that_the_change_does_not_show_is_shown_too():
    result = {"key": "t2", "before": {"status": "open"}, "after": {"status": "resolved"}}
    assert _unseen(CLOSE, result, []) == {}
    assert _unseen({**CLOSE, "refund": "500"}, result, []) == {"refund": "500"}
    assert _unseen({**CLOSE, "refund": "t2"}, result, []) == {"refund": "t2"}


def test_only_ids_and_times_are_shown_when_there_is_nothing_else():
    assert _telling({"orderId": "o1", "total": 5}) == {"total": 5}
    assert _telling({"orderId": "o1"}) == {"orderId": "o1"}
    assert len(_telling({"body": "x" * 900})["body"]) == 201
