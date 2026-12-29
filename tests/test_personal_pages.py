"""The pages of the web application with what is one person's own."""

import asyncio

import pytest_asyncio
from langchain_core.tools import tool
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from pages import words
from scripted import ScriptedModel
from test_agent_pages import ADMIN, ANN, BOB, agents, visiting  # noqa: F401
from test_connections import tracker  # noqa: F401
from test_custom import sql
from test_guard import waiting
from test_personal import github, sign_ins  # noqa: F401
from test_worker import finish, serving

from loop_server.agent import build_agent
from loop_server.connections import Connections
from loop_server.guard import Access
from loop_server.memory import Memory
from loop_server.signin import GITHUB
from loop_server.worker import Worker


@pytest_asyncio.fixture
async def enter(queue, agents, database_url, sign_ins):  # noqa: F811
    async with visiting(queue, database_url, sign_ins, internal_hosts=["127.0.0.1"]) as enter:
        yield enter


def account(browser, name):
    [one] = [one for one in browser.data["accounts"] if one["name"] == name]
    return one


async def test_connecting_github_with_a_code(enter, github, sign_ins):  # noqa: F811
    ann, bob = await enter(ANN), await enter(BOB)
    await ann.get("/connections")
    assert account(ann, "GitHub")["account"] == "" and account(ann, "Gmail")["problem"]
    await ann.send("/accounts", do="connect", service=GITHUB)
    assert ann.page.headers["location"] == "/connections"
    await ann.get("/connections")
    assert ann.data["code"]["code"] == "WDJB-MJHT"
    await bob.get("/connections")
    assert bob.data["code"] is None
    github.answers.append(github.tokens())
    async with asyncio.timeout(10):
        while not account(ann, "GitHub")["account"]:
            await asyncio.sleep(0.05)
            await ann.get("/connections")
    assert account(ann, "GitHub")["account"] == "alice-gh" and ann.data["code"] is None
    assert "token-" not in words(ann.page)
    assert await sign_ins.people() == [ANN]
    await bob.get("/connections")
    await bob.send("/accounts", do="disconnect", service=GITHUB)
    assert bob.page.status_code == 400 and await sign_ins.people() == [ANN]
    await ann.send("/accounts", do="disconnect", service=GITHUB)
    assert await sign_ins.people() == []


async def test_a_code_that_was_declined_and_one_that_was_given_up(enter, github, sign_ins):  # noqa: F811
    ann = await enter(ANN)
    await ann.get("/connections")
    github.answers.append("access_denied")
    await ann.send("/accounts", do="connect", service=GITHUB)
    async with asyncio.timeout(10):
        await ann.get("/connections")
        while not ann.data["code"]["problem"]:
            await asyncio.sleep(0.05)
            await ann.get("/connections")
    assert ann.data["code"]["code"] == ""
    # Once it is asked for again, the earlier code connects nothing.
    await ann.send("/accounts", do="connect", service=GITHUB)
    await ann.get("/connections")
    await ann.send("/accounts", do="disconnect", service=GITHUB)
    github.answers.append(github.tokens())
    await asyncio.sleep(0.3)
    assert await sign_ins.people() == []


async def test_a_key_and_a_link(queue, enter, tracker, sign_ins):  # noqa: F811
    connected = Connections(queue.pool, sign_ins, "http://127.0.0.1:8000", ["127.0.0.1"])
    tracker.sign_in = "key"
    made = await connected.add("tracker", f"{tracker.url}/mcp", None, ADMIN)
    ann = await enter(ANN)
    await ann.get("/connections")
    assert account(ann, "tracker")["how"] == "key"
    for wrong in ("nope", "", "x" * 5_001):
        await ann.send("/accounts", do="key", service=made.service, secret=wrong)
        assert ann.page.status_code == 400
        # What somebody typed as a key never comes back.
        assert not wrong or wrong not in ann.page.text
        await ann.get("/connections")
    await ann.send("/accounts", do="key", service=made.service, secret=" the-key ")
    await ann.get("/connections")
    assert account(ann, "tracker")["connected_at"] and "the-key" not in ann.page.text
    await connected.remove(made)

    tracker.sign_in = "register"
    made = await connected.add("tracker", f"{tracker.url}/mcp", None, ADMIN)
    await ann.get("/connections")
    await ann.send("/accounts", do="connect", service=made.service)
    assert ann.data["link"].startswith(f"{tracker.url}/authorize?")
    await ann.get("/connections")
    await ann.send("/accounts", do="connect", service="nothing")
    assert ann.page.status_code == 400


async def test_notes_and_booked_work_are_ones_own(queue, enter):
    ann, bob, admin = await enter(ANN), await enter(BOB), await enter(ADMIN)
    await ann.get("/settings?tab=you")
    await ann.send("/notes", do="note", text="Ann likes tables.")
    await ann.get("/settings?tab=you")
    await ann.send("/notes", do="note", text=" ")
    assert ann.page.status_code == 400
    talk = await queue.enqueue("remind me", requested_by=ANN)
    await sql(
        queue,
        "insert into schedules (id, thread_id, task, timezone, next_at, requested_by, "
        "booking_key) "
        "values (gen_random_uuid(), %s, 'Say hello', 'UTC', now() + interval '1 hour', %s, 'k')",
        *(talk.thread_id, ANN),
    )
    await ann.get("/settings?tab=you")
    [note], [booked] = ann.data["notes"], ann.data["booked"]
    assert note["text"] == "Ann likes tables." and booked["task"] == "Say hello"
    for other in (bob, admin):
        page = await other.get("/settings?tab=you")
        assert "tables" not in page and "Say hello" not in page
        await other.send("/notes", do="forget", id=note["id"])
        assert other.page.status_code == 400
        await other.get("/settings?tab=you")
        await other.send("/notes", do="cancel", id=booked["id"])
        assert other.page.status_code == 400
        await other.get("/settings?tab=you")
    assert len(await Memory(queue.pool).notes(ANN)) == 1
    for do in ("forget", "cancel"):
        for wrong in ("x", "", "9" * 30, "\u0660"):
            await ann.get("/settings?tab=you")
            await ann.send("/notes", do=do, id=wrong)
            assert ann.page.status_code == 400
    await ann.get("/settings?tab=you")
    await ann.send("/notes", do="forget", id=note["id"])
    await ann.get("/settings?tab=you")
    await ann.send("/notes", do="cancel", id=booked["id"])
    await ann.get("/settings?tab=you")
    assert ann.data["notes"] == [] and ann.data["booked"] == []


async def test_answering_what_an_agent_asks(queue, settings, enter):
    sent = []

    @tool
    def send(text: str) -> str:
        """Send it."""
        sent.append(text)
        return "sent"

    ann, admin = await enter(ANN), await enter(ADMIN)
    model = ScriptedModel(steps=["send"], args={"text": "One\u200b"})
    access = {"send": Access.ASK}
    agent = build_agent(model, AsyncPostgresSaver(queue.pool), queue, [send], access)
    for answer in ("decline", "approve"):
        async with serving(Worker(queue, agent, settings)):
            run = await queue.enqueue("go", requested_by=ANN)
            await waiting(queue, run)
            # An admin can read along, but the answer is Ann's.
            assert (await admin.get("/waiting")) and admin.data["asked"] == []
            await ann.get("/waiting")
            [asked] = ann.data["asked"]
            assert "One" in asked["text"] and "\u200b" not in asked["text"]
            form = {"run": asked["run"], "id": asked["id"]}
            await admin.send("/waiting", **form, answer="approve")
            assert admin.page.status_code == 400 and "no longer waiting" in words(admin.page)
            await ann.send("/waiting", **form, answer="maybe")
            assert ann.page.status_code == 400
            await ann.get("/waiting")
            await ann.send("/waiting", **form, answer=answer)
            assert ann.page.status_code == 303
            await finish(queue, run)
            await ann.get("/waiting")
            assert ann.data["asked"] == []
            await ann.send("/waiting", **form, answer="approve")
            assert ann.page.status_code == 400
        assert len(sent) == (answer == "approve")
