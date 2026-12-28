"""The pages on which people see and change agents, with the rules that also count in Slack."""

import re
from html import unescape

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessage
from scripted import ScriptedModel
from test_custom import ask, sql
from test_gmail import CLIENT
from test_knowledge import known  # noqa: F401

from loop_server.agent_pages import MAX_FORM_BYTES
from loop_server.config import UiSettings
from loop_server.custom import CustomAgents
from loop_server.models import Models
from loop_server.tuning import Tuning
from loop_server.ui import create_ui
from loop_server.visits import Visits

ADMIN, ANN, BOB, CAROL = (f"{name}@acme.test" for name in ("admin", "ann", "bob", "carol"))
URL = "http://127.0.0.1:8001"
JOB = {"name": "sales", "instructions": "Look up orders.\nBe brief.", "tools": ["loom"]}
OTHER = "openai:gpt-6-luna"


@pytest_asyncio.fixture
async def agents(queue):
    agents = CustomAgents(queue.pool)
    await agents.roles.give(ADMIN, "admin", "test")
    for person in (ANN, BOB):
        await agents.roles.give(person, "builder", "test")
    # Whom loop knows, without any role.
    await queue.enqueue("hi", requested_by=CAROL)
    return agents


class Browser:
    """One person's. It sends forms with what their page has in them, as a real one does."""

    def __init__(self, client, page=None):
        self.client, self.page = client, page

    async def get(self, path):
        self.page = await self.client.get(path)
        return unescape(self.page.text)

    async def send(self, path, agree=True, **fields):
        """Answers what is shown before the change, and makes it if there is nothing against it."""
        key = re.search(r'name="key" value="(\w+)"', self.page.text)[1]
        version = re.search(r'name="version" value="([\w-]+)"', self.page.text)
        form = {"key": key, "version": version[1] if version else "", **fields}
        self.page = await self.client.post(path, data=form)
        shown = unescape(self.page.text)
        if agree and self.page.status_code == 200 and 'name="sure"' in shown:
            left = {}
            for name, value in re.findall(
                r'type="hidden" name="([^"]*)" value="([^"]*)"', self.page.text
            ):
                left.setdefault(unescape(name), []).append(unescape(value))
            self.page = await self.client.post(path, data={**left, "sure": "yes"})
        return shown


@pytest_asyncio.fixture
async def enter(queue, agents, database_url, known):  # noqa: F811
    settings = UiSettings(
        database_url=database_url,
        ui_url=URL,
        model="anthropic:claude-sonnet-5-6",
        knowledge_url=known.url,
        loom_key_file=known.key_file,
        **CLIENT,
    )

    def make(settings):
        if settings.model not in ("anthropic:claude-sonnet-5-6", OTHER):
            raise ValueError("No key for it.")
        return ScriptedModel(messages=iter([AIMessage("")]))

    app, clients = create_ui(settings, models=Models(settings, make)), []

    async def enter(person):
        client = AsyncClient(transport=ASGITransport(app), base_url=URL)
        clients.append(client)
        client.cookies.set("loop_visit", await Visits(queue.pool).begin(person))
        return Browser(client)

    async with app.router.lifespan_context(app):
        yield enter
        for client in clients:
            await client.aclose()


async def make(queue, agents, person=ANN, **changes):
    return await agents.save(await ask(queue, person), {**JOB, **changes})


def setup(agent, **changes):
    fields = {"instructions": agent.instructions, "tools": agent.tools, "skills": agent.skills}
    return {"do": "setup", **fields, **changes}


async def test_a_builder_makes_an_agent_and_changes_it(queue, agents, enter):
    ann = await enter(ANN)
    assert "New agent" in await ann.get("/agents")
    text = "Find late orders.\n<b>Say</b> which."
    await ann.send("/agents", name="late-orders", instructions=text.replace("\n", "\r\n"))
    assert ann.page.headers["location"] == "/agents/late-orders"
    made = await agents.named("late-orders")
    assert (made.instructions, made.tools, made.owner) == (text, [], ANN)

    page = await ann.get("/agents/late-orders")
    assert "&lt;b&gt;Say" in ann.page.text and "in the Slack channel" in page
    changed = setup(made, instructions="Find late orders.\nBe brief.", tools=["loom", "documents"])
    shown = await ann.send("/agents/late-orders", agree=False, **changed)
    assert "2 changes to late-orders, not saved yet" in shown and "Save as version 2" in shown
    assert "- <b>Say</b> which." in shown and "+ Be brief." in shown
    assert "Look up business data, Search documents" in shown
    assert (await agents.named("late-orders")).version == made.version

    await ann.get("/agents/late-orders")
    await ann.send("/agents/late-orders", **changed)
    assert ann.page.status_code == 303
    now = await agents.named("late-orders")
    assert now.instructions.endswith("Be brief.") and now.tools == ["documents", "loom"]
    versions = await ann.get("/agents/late-orders?tab=versions")
    assert "Changed: instructions, tools" in versions and "In use" in versions
    await ann.send("/agents/late-orders?tab=versions", do="restore", number="1")
    assert ann.page.headers["location"] == "/agents/late-orders?tab=versions"
    assert (await agents.named("late-orders")).instructions == text


async def test_what_was_typed_is_not_lost(queue, agents, enter):
    made, ann = await make(queue, agents), await enter(ANN)
    await ann.get("/agents")
    page = await ann.send("/agents", name="sales", instructions="Mine")
    assert ann.page.status_code == 400 and "That name is taken" in page and "\nMine<" in page
    await ann.get("/agents/sales")
    page = await ann.send("/agents/sales", **setup(made, instructions="New", tools=["nothing"]))
    assert "No such tool: nothing" in page and "\nNew<" in page
    await ann.get("/agents/sales")
    page = await ann.send("/agents/sales", **setup(made, instructions="New", edit="yes"))
    assert "\nNew<" in page and "Look at the changes" in page
    page = await ann.send("/agents/sales", **setup(made))
    assert "Nothing is different" in page
    assert (await agents.named("sales")).version == made.version


async def test_a_change_that_someone_else_made_meanwhile_is_not_undone(queue, agents, enter):
    made, ann = await make(queue, agents), await enter(ANN)
    await ann.get("/agents/sales")
    await agents.save(await ask(queue, ADMIN), {**JOB, "instructions": "By the admin"})
    for sure in ({}, {"sure": "yes"}):
        old = ann.page
        page = await ann.send("/agents/sales", **setup(made, instructions="By Ann"), **sure)
        assert "Someone changed this agent" in page
        ann.page = old
    assert (await agents.named("sales")).instructions == "By the admin"


CHANGES = [
    {"do": "setup", "instructions": "Mine now"},
    {"do": "pause"},
    {"do": "remove"},
    {"do": "restore", "number": "1"},
    {"do": "teach", "text": "Mine now."},
    {"do": "unteach", "text": "Known."},
    {"do": "model", "model": OTHER},
]


@pytest.mark.parametrize("person", [BOB, CAROL])
@pytest.mark.parametrize("sure", [{}, {"sure": "yes", "seen": "anthropic:claude-sonnet-5-6"}])
async def test_others_can_look_but_not_change(
    queue,
    agents,
    enter,
    known,  # noqa: F811
    person,
    sure,
):
    await make(queue, agents, instructions="Before")
    made = await make(queue, agents, tools=["knowledge"])
    await known.add(made.id, ANN, "k1", "Known.")
    other = await enter(person)
    page = await other.get("/agents/sales")
    assert "Be brief." in page and "Look at the changes" not in page and "Pause" not in page
    assert "Known." in await other.get("/agents/sales?tab=knows")
    # As nothing on this page is for them to send, the key is from another one.
    await other.get("/agents/sales")
    for change in CHANGES:
        here = other.page
        shown = await other.send("/agents/sales", agree=False, **change, **sure)
        assert other.page.status_code == 400, change
        assert re.search("builder or admin|belongs to|Only", shown), change
        other.page = here
    assert await agents.named("sales") == made
    assert [one.text for one in await known.entries(made.id, ANN)] == ["Known."]
    assert await Tuning(queue.pool).models() == {}
    if person == CAROL:
        assert "New agent" not in await other.get("/agents")
        await other.get("/agents/sales")
        await other.send("/agents", name="mine", instructions="x")
        assert await agents.named("mine") is None


async def test_forms_count_only_from_the_persons_own_page(queue, agents, enter):
    made, ann, admin = await make(queue, agents), await enter(ANN), await enter(ADMIN)
    await admin.get("/agents")
    form = {"do": "pause", "version": str(made.version)}
    theirs = re.search(r'name="key" value="(\w+)"', admin.page.text)[1]
    for key in ({}, {"key": ""}, {"key": "é"}, {"key": theirs}):
        page = await ann.client.post("/agents/sales", data=form | key)
        assert page.status_code == 403
    page = await ann.client.post("/agents/sales", data={"text": "x" * MAX_FORM_BYTES})
    assert page.status_code == 413
    ann.client.cookies.clear()
    assert (await ann.client.post("/agents/sales", data=form)).status_code == 401
    assert (await ann.client.get("/agents")).status_code == 401
    assert not (await agents.named("sales")).paused


async def test_pausing_and_removing(queue, agents, enter):
    await make(queue, agents)
    ann = await enter(ANN)
    for do, is_paused in (("pause", True), ("pause", True), ("resume", False)):
        await ann.get("/agents")
        await ann.send("/agents/sales", do=do, back="list")
        assert ann.page.headers["location"] == "/agents"
        assert (await agents.named("sales")).paused == is_paused
    await ann.get("/agents/sales")
    assert "gone for everyone" in await ann.send("/agents/sales", agree=False, do="remove")
    assert await agents.named("sales")
    await ann.get("/agents/sales")
    await ann.send("/agents/sales", do="remove")
    assert await agents.named("sales") is None
    await ann.get("/agents/sales")
    assert ann.page.status_code == 404


async def test_a_schedule(queue, agents, enter):
    made, ann = await make(queue, agents), await enter(ANN)
    daily = {"days": "1-5", "time": "09:30", "timezone": "Asia/Kolkata"}
    for wrong in ({"time": "25:00"}, {"timezone": "Nowhere"}, {"timezone": ""}, {"days": "* *"}):
        await ann.get("/agents/sales")
        await ann.send("/agents/sales", **setup(made, **daily | wrong))
        assert ann.page.status_code == 400, wrong
    await ann.get("/agents/sales")
    shown = await ann.send("/agents/sales", **setup(made, **daily))
    assert "Weekdays at 09:30 (Asia/Kolkata)" in shown and "Runs as" in shown
    now = await agents.named("sales")
    assert (now.cron, now.timezone, now.runner) == ("30 9 * * 1-5", "Asia/Kolkata", ANN)
    assert now.channel == made.channel and now.next_at

    # An admin who changes it does not take over whose access it uses, and Ann has to agree again.
    admin = await enter(ADMIN)
    assert 'value="1-5" selected' in await admin.get("/agents/sales")
    shown = await admin.send(
        "/agents/sales",
        **setup(now, instructions="Else", days="1-5", time="09:30"),
        timezone="Asia/Kolkata",
    )
    assert f"{ANN} has to agree again" in shown and "Runs as" not in shown
    now = await agents.named("sales")
    assert now.runner == ANN and now.waits_for == ANN
    assert f"{ANN} has to agree" in await admin.get("/agents")
    await admin.get("/agents/sales")
    await admin.send("/agents/sales", **setup(now, days=""))
    now = await agents.named("sales")
    assert now.cron is None and now.next_at is None and now.runs_as is None


async def test_an_unusual_schedule_stays(queue, agents, enter):
    made = await make(queue, agents, cron="0 9 1 * *", timezone="Asia/Kolkata")
    ann = await enter(ANN)
    assert "As it is: 0 9 1 * *" in await ann.get("/agents/sales")
    await ann.send("/agents/sales", **setup(made, instructions="x", days="as-it-is", time="10:00"))
    now = await agents.named("sales")
    assert (now.instructions, now.cron, now.timezone) == ("x", "0 9 1 * *", "Asia/Kolkata")


async def test_what_an_agent_knows(queue, agents, enter, known):  # noqa: F811
    made, ann = await make(queue, agents, tools=["knowledge"]), await enter(ANN)
    assert "learned nothing" in await ann.get("/agents/sales?tab=knows")
    await ann.send("/agents/sales", do="teach", text="  Refunds need  Ann. ")
    assert ann.page.headers["location"] == "/agents/sales?tab=knows"
    [entry] = await known.entries(made.id, ANN)
    assert (entry.text, entry.added_by) == ("Refunds need Ann.", ANN)
    assert "Refunds need Ann." in await ann.get("/agents/sales?tab=knows")
    assert "It knows this already" in await ann.send(
        "/agents/sales", do="teach", text="Refunds need Ann."
    )
    await ann.send("/agents/sales", do="unteach", text="Refunds need Ann.")
    assert await known.entries(made.id, ANN) == []


async def test_only_admins_choose_the_model(queue, agents, enter):
    made, ann, admin = await make(queue, agents), await enter(ANN), await enter(ADMIN)
    assert "Only admins can change it" in await ann.get("/agents/sales")
    assert OTHER in await admin.get("/agents/sales")
    shown = await admin.send("/agents/sales", agree=False, do="model", model=OTHER)
    assert "All that it reads then goes to OpenAI" in shown
    tuning = Tuning(queue.pool)
    assert await tuning.models() == {}
    await admin.get("/agents/sales")
    await admin.send("/agents/sales", do="model", model=OTHER)
    assert await tuning.models() == {made.id: OTHER}
    await admin.get("/agents/sales")
    page = await admin.send("/agents/sales", do="model", model="openai:other")
    assert "cannot be used" in page


async def test_the_agent_for_someones_email_is_theirs_alone(queue, agents, enter):
    await sql(
        queue, "insert into mailboxes (address, person, bookmark) values (%s, %s, 1)", ANN, ANN
    )
    mine = await agents.for_inbox(ANN)
    admin, ann = await enter(ADMIN), await enter(ANN)
    assert f'href="/agents/{mine.name}"' not in await admin.get("/agents")
    await admin.get(f"/agents/{mine.name}")
    assert admin.page.status_code == 404
    page = await ann.get(f"/agents/{mine.name}")
    assert "only an admin can give it tools" in page and 'value="github"' not in page
    await ann.send(f"/agents/{mine.name}", do="setup", instructions="Keep it short.")
    now = await agents.named(mine.name)
    assert now.instructions == "Keep it short." and now.built_in == "email"
    await ann.get(f"/agents/{mine.name}")
    page = await ann.send(f"/agents/{mine.name}", do="setup", instructions="x", tools="github")
    assert "only an admin can give it tools" in page and (await agents.named(mine.name)) == now


async def test_the_agent_of_the_settings(queue, agents, enter):
    await agents.from_settings(["acme/shop"])
    admin, ann = await enter(ADMIN), await enter(ANN)
    assert "Look at the changes" not in await ann.get("/agents/pull-requests")
    page = await admin.get("/agents/pull-requests")
    assert "Remove this agent" not in page and 'value="github"' in page
    shown = await admin.send(
        "/agents/pull-requests", do="setup", instructions="Name the risk.", tools="github"
    )
    assert "could hold hidden instructions" in shown
    now = await agents.named("pull-requests")
    assert now.tools == ["github"] and now.watches == ["acme/shop"]


async def test_the_runs_in_the_list(queue, agents, enter):
    made = await make(queue, agents)
    for person, status in ((ANN, "failed"), (ANN, "succeeded"), (BOB, "succeeded")):
        run = await queue.enqueue("hi", requested_by=person, agent=made.key)
        await sql(queue, "update runs set status = %s where id = %s", status, run.id)
    for person, runs, failed in ((ADMIN, "3 runs", "1 failed"), (BOB, "1 run", "none failed")):
        page = await (await enter(person)).get("/agents")
        row = re.search(r'href="/agents/sales".*?</tr>', page, re.S)[0]
        assert runs in row and failed in row
