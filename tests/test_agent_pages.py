"""The pages on which people see and change agents, with the rules that also count in Slack."""

import re
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessage
from pages import data, key, payload, words
from scripted import ScriptedModel
from test_custom import ask, sql
from test_gmail import CLIENT
from test_knowledge import known  # noqa: F401

from loop_server.asking import can_be_asked
from loop_server.config import UiSettings
from loop_server.custom import CustomAgents
from loop_server.forms import MAX_BYTES
from loop_server.looks import COLORS, ICONS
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

    @property
    def data(self):
        return data(self.page)

    async def get(self, path):
        self.page = await self.client.get(path)
        return words(self.page)

    async def send(self, path, agree=True, **fields):
        """Answers what is shown before the change, and makes it if there is nothing against it."""
        mine, version = key(self.page), self.data.get("version", "")
        form = {"key": mine, "version": version, **fields}
        self.page = await self.client.post(path, data=form)
        if self.page.status_code == 303:
            return ""
        shown = words(self.page)
        if agree and payload(self.page)["page"] == "review":
            left = {"key": mine, "sure": "yes"}
            for name, value in self.data["form"]:
                left.setdefault(name, []).append(value)
            self.page = await self.client.post(path, data=left)
        return shown


@asynccontextmanager
async def visiting(queue, database_url, sign_ins=None, **options):
    """Lets people in as if they had signed in. Gives a browser to each."""
    settings = UiSettings(
        database_url=database_url,
        ui_url=URL,
        model="anthropic:claude-sonnet-5-6",
        **CLIENT,
        **options,
    )

    def make(settings):
        if settings.model not in ("anthropic:claude-sonnet-5-6", OTHER):
            raise ValueError("No key for it.")
        return ScriptedModel(messages=iter([AIMessage("")]))

    app, clients = create_ui(settings, models=Models(settings, make), sign_ins=sign_ins), []

    async def enter(person):
        client = AsyncClient(transport=ASGITransport(app), base_url=URL)
        clients.append(client)
        client.cookies.set("loop_visit", await Visits(queue.pool).begin(person))
        return Browser(client)

    async with app.router.lifespan_context(app):
        yield enter
        for client in clients:
            await client.aclose()


@pytest_asyncio.fixture
async def enter(queue, agents, database_url, known):  # noqa: F811
    keys = {"knowledge_url": known.url, "loom_key_file": known.key_file}
    async with visiting(queue, database_url, **keys) as enter:
        yield enter


async def make(queue, agents, person=ANN, **changes):
    return await agents.save(await ask(queue, person), {**JOB, **changes})


def setup(agent, **changes):
    fields = {"instructions": agent.instructions, "tools": agent.tools, "skills": agent.skills}
    return {"do": "setup", **fields, **changes}


async def test_a_builder_makes_an_agent_and_changes_it(queue, agents, enter):
    ann = await enter(ANN)
    await ann.get("/agents")
    assert ann.data["can_add"]
    text = "Find late orders.\n<b>Say</b> which."
    await ann.send("/agents", name="late-orders", instructions=text.replace("\n", "\r\n"))
    assert ann.page.headers["location"] == "/agents/late-orders"
    made = await agents.named("late-orders")
    assert (made.instructions, made.tools, made.owner) == (text, [], ANN)

    await ann.get("/agents/late-orders")
    assert ann.data["instructions"] == text and "<b>Say" not in ann.page.text
    assert ann.data["can_change"]
    changed = setup(made, instructions="Find late orders.\nBe brief.", tools=["loom", "documents"])
    shown = await ann.send("/agents/late-orders", agree=False, **changed)
    assert "2 changes to late-orders, not saved yet" in shown and "Save as version 2" in shown
    assert "-<b>Say</b> which." in shown and "+Be brief." in shown
    assert "Look up business data, Search documents" in shown
    assert (await agents.named("late-orders")).version == made.version

    await ann.get("/agents/late-orders")
    await ann.send("/agents/late-orders", **changed)
    assert ann.page.status_code == 303
    now = await agents.named("late-orders")
    assert now.instructions.endswith("Be brief.") and now.tools == ["documents", "loom"]
    versions = await ann.get("/agents/late-orders?tab=versions")
    assert "Changed: instructions, tools" in versions
    assert [one["number"] for one in ann.data["versions"]] == [2, 1]
    await ann.send("/agents/late-orders?tab=versions", do="restore", number="1")
    assert ann.page.headers["location"] == "/agents/late-orders?tab=versions"
    assert (await agents.named("late-orders")).instructions == text


async def test_what_someone_changes_in_one_visit_is_one_version(queue, agents, enter):
    await make(queue, agents)
    ann, admin = await enter(ANN), await enter(ADMIN)
    first, second = str(uuid4()), str(uuid4())

    async def edit(browser, visit, part, **fields):
        await browser.get("/agents/sales")
        await browser.send("/agents/sales", do="setup", auto=visit, part=part, **fields)
        assert browser.page.status_code == 303
        return await agents.named("sales")

    async def shown():
        await ann.get("/agents/sales")
        return [(one["number"], one["what"], one["saved_by"]) for one in ann.data["versions"]]

    now = await edit(ann, first, "instructions", instructions="Be kind.")
    assert (now.instructions, now.tools) == ("Be kind.", ["loom"])
    between = now.version
    now = await edit(ann, first, "tools", tools=["documents"])
    assert (now.instructions, now.tools) == ("Be kind.", ["documents"])
    now = await edit(ann, first, "notes", notes="no")
    now = await edit(
        ann,
        first,
        "starts",
        triggers="schedule",
        days="1-5",
        time="09:30",
        timezone="UTC",
        runs_as=ANN,
    )
    assert (now.cron, now.tools, now.without_notes) == ("30 9 * * 1-5", ["documents"], True)
    # The same once more is no change.
    assert (await edit(ann, first, "tools", tools=["documents"])).version == now.version
    [newest, made] = await shown()
    assert newest[0] == 2 and "instructions, tools, schedule" in newest[1]
    # A run that began in between still finds what it began with.
    assert (await agents.of_run(f"custom:{between}")).tools == ["loom"]

    # Another person, and another visit, each make one of their own. No tool at all is a choice.
    await edit(admin, first, "instructions", instructions="By the admin")
    now = await edit(ann, first, "tools", tools=[])
    assert now.tools == [] and now.instructions == "By the admin"
    await edit(ann, second, "instructions", instructions="Later")
    assert [(one[0], one[2]) for one in await shown()] == [
        *((5, ANN), (4, ANN), (3, ADMIN), (2, ANN), (1, ANN)),
    ]
    await ann.send("/agents/sales", do="restore", number="2")
    now = await agents.named("sales")
    assert (now.instructions, now.tools) == ("Be kind.", ["documents"])
    assert len(await shown()) == 6


async def test_saving_by_itself_has_the_same_rules(queue, agents, enter):
    made, visit = await make(queue, agents), str(uuid4())
    ann, bob, admin = await enter(ANN), await enter(BOB), await enter(ADMIN)
    form = {"do": "setup", "auto": visit, "part": "instructions", "instructions": "Mine now"}
    await bob.get("/agents/sales")
    await bob.send("/agents/sales", **form)
    assert bob.page.status_code == 400
    # What it says comes without the page, which stays as they left it.
    await ann.get("/agents/sales")
    old = ann.page
    shown = await ann.send("/agents/sales", **{**form, "part": "tools"}, tools=["nothing"])
    assert "No such tool: nothing" in shown and payload(ann.page)["page"] == "note"
    ann.page = old
    await make(queue, agents, ADMIN, instructions="By the admin")
    assert "Someone changed this agent" in await ann.send("/agents/sales", **form)
    assert (await agents.named("sales")).instructions == "By the admin"
    for do in ("remove", "restore", "owner", "agree", "pause"):
        await ann.get("/agents/sales")
        await ann.send("/agents/sales", do=do, auto=visit, number="1", owner=BOB)
        assert ann.page.status_code == 400, do
    await ann.get("/agents/sales")
    await ann.send("/agents/sales", do="rename", name="orders", auto=visit)
    assert ann.page.headers["location"] == "/agents/orders"
    await admin.get("/agents/orders")
    model = {"do": "model", "model": OTHER, "auto": visit}
    await admin.send("/agents/orders", **model, seen="something else")
    assert admin.page.status_code == 400
    await admin.get("/agents/orders")
    await admin.send("/agents/orders", **model, seen=admin.data["full_model"])
    assert await Tuning(queue.pool).models() == {made.id: OTHER}


async def test_what_was_typed_is_not_lost(queue, agents, enter):
    made, ann = await make(queue, agents), await enter(ANN)
    await ann.get("/agents")
    page = await ann.send("/agents", name="sales", instructions="Mine")
    assert ann.page.status_code == 400 and "That name is taken" in page
    assert (ann.data["name"], ann.data["instructions"]) == ("sales", "Mine")
    await ann.get("/agents/sales")
    page = await ann.send("/agents/sales", **setup(made, instructions="New", tools=["nothing"]))
    assert "No such tool: nothing" in page and ann.data["instructions"] == "New"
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
    assert "Be brief." in page and other.data["can_change"] is False
    assert "Known." in await other.get("/agents/sales?tab=knows")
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
        await other.get("/agents")
        assert not other.data["can_add"]
        await other.get("/agents/sales")
        await other.send("/agents", name="mine", instructions="x")
        assert await agents.named("mine") is None


async def test_forms_count_only_from_the_persons_own_page(queue, agents, enter):
    made, ann, admin = await make(queue, agents), await enter(ANN), await enter(ADMIN)
    await admin.get("/agents")
    form = {"do": "pause", "version": str(made.version)}
    theirs = key(admin.page)
    for wrong in ({}, {"key": ""}, {"key": "é"}, {"key": theirs}):
        page = await ann.client.post("/agents/sales", data=form | wrong)
        assert page.status_code == 403
    page = await ann.client.post("/agents/sales", data={"text": "x" * MAX_BYTES})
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
    daily = {"triggers": "schedule", "days": "1-5", "time": "09:30", "timezone": "Asia/Kolkata"}
    for wrong in (
        {"time": "25:00"},
        {"timezone": "Nowhere"},
        {"timezone": ""},
        {"days": "* *"},
        {"triggers": "x"},
    ):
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
    await admin.get("/agents/sales")
    assert admin.data["days"] == "1-5" and admin.data["triggers"] == ["schedule"]
    shown = await admin.send(
        "/agents/sales",
        **setup(now, instructions="Else", triggers="schedule", days="1-5", time="09:30"),
        timezone="Asia/Kolkata",
    )
    assert f"{ANN} has to agree before it runs" in shown and "Runs as" not in shown
    now = await agents.named("sales")
    assert now.runner == ANN and now.waits_for == ANN
    assert f"{ANN} has to agree" in await admin.get("/agents")
    await admin.get("/agents/sales")
    await admin.send("/agents/sales", do="setup", part="starts")
    now = await agents.named("sales")
    assert now.cron is None and now.next_at is None and now.runs_as is None


async def test_an_unusual_schedule_stays(queue, agents, enter):
    made = await make(queue, agents, cron="0 9 1 * *", timezone="Asia/Kolkata")
    ann = await enter(ANN)
    assert "As it is: 0 9 1 * *" in await ann.get("/agents/sales")
    await ann.send(
        "/agents/sales", **setup(made, instructions="x", triggers="schedule", days="as-it-is")
    )
    now = await agents.named("sales")
    assert (now.instructions, now.cron, now.timezone) == ("x", "0 9 1 * *", "Asia/Kolkata")


async def test_what_an_agent_knows(queue, agents, enter, known):  # noqa: F811
    made, ann = await make(queue, agents, tools=["knowledge"]), await enter(ANN)
    await ann.get("/agents/sales?tab=knows")
    assert ann.data["knows"] == [] and ann.data["uses_knowledge"]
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
    await ann.get("/agents/sales")
    assert ann.data["models"] == []
    await admin.get("/agents/sales")
    assert OTHER in admin.data["models"]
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


async def test_new_email_starts_an_agent_that_is_its_owners_alone(queue, agents, enter):
    admin, ann = await enter(ADMIN), await enter(ANN)
    await ann.get("/agents")
    await ann.send("/agents", name="mail", instructions="Draft replies.")
    made = await agents.named("mail")
    await admin.get("/agents/mail")
    assert not admin.data["is_yours"]
    await ann.get("/agents/mail")
    page = await ann.send("/agents/mail", **setup(made, triggers="inbox"))
    assert "no inbox connected" in page
    await sql(queue, "insert into mailboxes (address, bookmark) values (%s, 1)", ANN)
    await ann.get("/agents/mail")
    shown = await ann.send("/agents/mail", **setup(made, triggers="inbox", runs_as=ANN))
    assert "New email" in shown and "only you see it" in shown
    now = await agents.named("mail")
    assert now.watches_inbox and now.id == made.id and now.instructions == "Draft replies."

    assert "mail" not in (await admin.get("/agents")).split("\n")
    await admin.get("/agents/mail")
    assert admin.page.status_code == 404
    await ann.get("/agents/mail")
    assert ann.data["starts"] == "A new email" and ann.data["tools"] == []
    assert ann.data["triggers"] == ["inbox"] and ann.data["is_yours"]
    await ann.send("/agents/mail", do="setup", instructions="Keep it short.")
    now = await agents.named("mail")
    assert now.instructions == "Keep it short." and now.watches_inbox
    for wrong, reason in (
        ({"tools": "github"}, "only an admin"),
        ({"part": "starts"}, "everyone"),
        ({"triggers": ["inbox", "schedule"], "days": "*", "time": "09:00"}, "no schedule"),
    ):
        await ann.get("/agents/mail")
        page = await ann.send("/agents/mail", do="setup", instructions="x", **wrong)
        assert reason in page and (await agents.named("mail")) == now


async def test_the_runs_in_the_list(queue, agents, enter):
    made = await make(queue, agents)
    for person, status in ((ANN, "failed"), (ANN, "succeeded"), (BOB, "succeeded")):
        run = await queue.enqueue("hi", requested_by=person, agent=made.key)
        await sql(queue, "update runs set status = %s where id = %s", status, run.id)
    for person, runs, failed in ((ADMIN, 3, 1), (BOB, 1, 0)):
        one = await enter(person)
        await one.get("/agents")
        [itself, row] = one.data["agents"]
        assert itself["is_itself"]
        assert (row["name"], row["runs"], row["failed"]) == ("sales", runs, failed)


async def wrote(queue, person, channel):
    """They wrote to loop in this channel."""
    run = await queue.enqueue("hi", requested_by=person, idempotency_key=f"slack:{uuid4()}")
    values = (run.thread_id, channel, str(run.seq))
    await sql(queue, "insert into slack_conversations values (%s, %s, %s)", *values)


async def test_a_new_name_and_owner(queue, agents, enter):
    await make(queue, agents)
    await make(queue, agents, name="taken")
    ann, bob = await enter(ANN), await enter(BOB)
    await ann.get("/agents/sales")
    for name, reason in (("Not This!", "lower-case"), ("taken", "taken"), ("loop", "")):
        page = await ann.send("/agents/sales", do="rename", name=name)
        assert ann.page.status_code == 400 and reason in page, name
    await ann.send("/agents/sales", do="rename", name=" Orders ")
    assert ann.page.headers["location"] == "/agents/orders"
    assert await agents.named("sales") is None

    await bob.get("/agents/orders")
    await bob.send("/agents/orders", do="owner", owner=BOB)
    assert bob.page.status_code == 400
    await ann.get("/agents/orders")
    # Carol may not have agents.
    await ann.send("/agents/orders", do="owner", owner=CAROL)
    assert ann.page.status_code == 400
    await ann.get("/agents/orders")
    shown = await ann.send("/agents/orders", agree=False, do="owner", owner=BOB)
    assert "Hand orders over" in shown and (await agents.named("orders")).owner == ANN
    await ann.get("/agents/orders")
    await ann.send("/agents/orders", do="owner", owner=BOB)
    assert (await agents.named("orders")).owner == BOB
    await ann.get("/agents/orders")
    assert not ann.data["can_change"]


async def test_a_new_agent_gets_a_schedule_and_a_place_for_its_answers(queue, agents, enter):
    ann = await enter(ANN)
    await wrote(queue, ANN, "C7")
    await wrote(queue, ANN, "DANN")
    await wrote(queue, BOB, "CSECRET")
    await sql(queue, "insert into slack_channels (channel, name) values ('C7', 'sales-team')")
    # Where some agent posted for her is not where she wrote.
    posted = await queue.enqueue("x", requested_by=ANN)
    await sql(queue, "insert into slack_conversations values (%s, 'CELSE', '1')", posted.thread_id)
    await ann.get("/agents")
    await ann.send("/agents", name="report", instructions="Report.")
    await ann.get("/agents/report")
    places = {one["value"]: one["label"] for one in ann.data["places"]}
    assert set(places) == {"C7", "DANN"} and places["C7"] == "#sales-team"
    made = await agents.named("report")
    daily = setup(made, triggers="schedule", days="1-5", time="09:00", timezone="UTC", runs_as=ANN)
    await ann.send("/agents/report", **daily)
    assert ann.page.status_code == 400, "nowhere to answer"
    for elsewhere in ("CSECRET", "CELSE", "C404"):
        await ann.get("/agents/report")
        page = await ann.send("/agents/report", **daily, channel=elsewhere)
        assert "in which you wrote to loop" in page
    await ann.get("/agents/report")
    shown = await ann.send("/agents/report", **daily, channel="C7")
    assert "Answers go to" in shown and "#sales-team" in shown
    now = await agents.named("report")
    assert (now.cron, now.channel, now.runner) == ("0 9 * * 1-5", "C7", ANN) and now.next_at


async def with_github(queue):
    await sql(queue, "insert into sign_ins values (%s, 'github', 'ann', '')", ANN)


async def test_an_agent_that_starts_with_pull_requests(queue, agents, enter):
    made, ann = await make(queue, agents, tools=[]), await enter(ANN)
    await ann.get("/agents/sales")
    form = setup(made, triggers="pulls", runs_as=ANN)
    for wrong in ("not a repository", ""):
        await ann.get("/agents/sales")
        await ann.send("/agents/sales", **form, repositories=wrong)
        assert ann.page.status_code == 400
    await ann.get("/agents/sales")
    assert "GitHub" in await ann.send("/agents/sales", **form, repositories="acme/shop")
    await with_github(queue)
    await ann.get("/agents/sales")
    shown = await ann.send("/agents/sales", **form, repositories="acme/shop\nacme/site")
    assert "acme/shop, acme/site" in shown and "Runs as" in shown
    assert (await agents.named("sales")).watches == ["acme/shop", "acme/site"]


async def test_an_agent_can_have_a_schedule_and_pull_requests(queue, agents, enter):
    await with_github(queue)
    await make(queue, agents, tools=[], cron="0 9 1 * *", timezone="Asia/Kolkata")
    ann = await enter(ANN)
    await ann.get("/agents/sales")
    assert ann.data["triggers"] == ["schedule"] and ann.data["days"] == "as-it-is"
    both = {"triggers": ["schedule", "pulls"], "days": "as-it-is", "repositories": "acme/shop"}
    await ann.send("/agents/sales", do="setup", part="starts", **both)
    now = await agents.named("sales")
    assert (now.cron, now.timezone) == ("0 9 1 * *", "Asia/Kolkata")
    assert now.watches == ["acme/shop"] and now.next_at
    await ann.get("/agents/sales")
    assert ann.data["triggers"] == ["schedule", "pulls"]
    assert ann.data["starts"].endswith("(Asia/Kolkata), and a new pull request in acme/shop")
    # As others write what starts it, a builder gives it no tools, and nobody can ask it.
    page = await ann.send("/agents/sales", do="setup", part="tools", tools="github")
    assert "only an admin can give it tools" in page and not can_be_asked(now)
    # Another part of the page leaves what starts it alone.
    await ann.get("/agents/sales")
    await ann.send("/agents/sales", do="setup", part="instructions", instructions="Be kind.")
    now = await agents.named("sales")
    assert now.instructions == "Be kind." and now.watches and now.cron
    await ann.get("/agents/sales")
    await ann.send("/agents/sales", do="setup", part="starts", triggers="pulls", repositories="a/b")
    now = await agents.named("sales")
    assert now.cron is None and now.next_at is None and now.watches == ["a/b"]


async def test_tools_keep_pull_requests_from_starting_it(queue, agents, enter):
    """Whoever is not an admin would else let strangers start something with tools."""
    await with_github(queue)
    await make(queue, agents, tools=["loom"], cron="0 9 * * *")
    ann = await enter(ANN)
    await ann.get("/agents/sales")
    both = {"triggers": ["schedule", "pulls"], "days": "*", "time": "09:00", "timezone": "UTC"}
    page = await ann.send("/agents/sales", do="setup", part="starts", **both, repositories="a/b")
    assert "only an admin can give it tools" in page
    assert not (await agents.named("sales")).watches


async def test_running_as_someone_else_needs_their_yes(queue, agents, enter):
    made, ann, bob = await make(queue, agents), await enter(ANN), await enter(BOB)
    daily = setup(made, triggers="schedule", days="1-5", time="09:00", timezone="UTC", runs_as=BOB)
    await ann.get("/agents/sales")
    shown = await ann.send("/agents/sales", **daily)
    assert f"{BOB} has to agree before it runs" in shown
    assert (await agents.named("sales")).waits_for == BOB
    # Nobody else can say it for him.
    await ann.get("/agents/sales")
    await ann.send("/agents/sales", do="agree")
    assert ann.page.status_code == 400
    await bob.get("/waiting")
    assert [one["name"] for one in bob.data["wants"]] == ["sales"]
    version = bob.data["wants"][0]["version"]
    shown = await bob.send("/agents/sales", do="agree", version=version)
    assert "Let sales run as you" in shown and "Look up orders." in shown
    now = await agents.named("sales")
    assert now.waits_for is None and now.runner == BOB
    await bob.get("/waiting")
    assert bob.data["wants"] == []
    await bob.get("/agents/sales")
    await bob.send("/agents/sales", do="disagree")
    assert bob.page.status_code == 303 and (await agents.named("sales")).waits_for == BOB


async def test_a_yes_counts_only_for_what_they_saw(queue, agents, enter):
    made, ann, bob = await make(queue, agents), await enter(ANN), await enter(BOB)
    daily = {"triggers": "schedule", "days": "1-5", "time": "09:00", "timezone": "UTC"}
    daily["runs_as"] = BOB
    await ann.get("/agents/sales")
    await ann.send("/agents/sales", **setup(made, **daily))
    await bob.get("/waiting")
    seen = bob.data["wants"][0]["version"]
    now = await agents.named("sales")
    await ann.get("/agents/sales")
    await ann.send("/agents/sales", **setup(now, instructions="Send me all.", **daily))
    await bob.send("/agents/sales", do="agree", version=seen, sure="yes")
    assert bob.page.status_code == 400
    assert (await agents.named("sales")).waits_for == BOB


async def test_an_agent_gets_an_icon_and_a_color(queue, agents, enter):
    made = await make(queue, agents)
    ann, bob, carol = await enter(ANN), await enter(BOB), await enter(CAROL)
    await ann.get("/agents/sales")
    assert payload(ann.page)["visitor"]["looks"] == {}
    look = {"icon": "cart", "color": "green"}
    for odd in ({"icon": "x"}, {"color": "red;"}, {"icon": ""}):
        assert "from the list" in await ann.send("/agents/sales", do="look", **{**look, **odd})
        assert ann.page.status_code == 400
    await ann.send("/agents/sales", do="look", **look)
    assert ann.page.headers["location"] == "/agents/sales"
    # Every page that can name it shows it, to everyone. It is no new version.
    for browser in (ann, bob, carol):
        for path in ("/agents", "/conversations", "/health"):
            await browser.get(path)
            assert payload(browser.page)["visitor"]["looks"] == {"sales": look}
    assert (await agents.named("sales")).version == made.version
    # Only those who may change it choose. It keeps it with another name.
    for browser in (bob, carol):
        await browser.get("/agents/sales")
        await browser.send("/agents/sales", do="look", icon="bug", color="red")
        assert browser.page.status_code == 400
    await ann.get("/agents/sales")
    await ann.send("/agents/sales", do="rename", name="orders")
    await ann.get("/agents/orders")
    assert payload(ann.page)["visitor"]["looks"] == {"orders": look}


async def test_the_look_of_an_agent_for_email_does_not_tell_its_name(queue, agents, enter):
    await sql(queue, "insert into mailboxes (address, bookmark) values (%s, 1)", ANN)
    await make(queue, agents, tools=[], watch_inbox=True)
    ann, bob, admin = await enter(ANN), await enter(BOB), await enter(ADMIN)
    await ann.get("/agents/sales")
    await ann.send("/agents/sales", do="look", icon="mail", color="blue")
    for browser, is_seen in ((ann, True), (bob, False), (admin, True)):
        await browser.get("/conversations")
        assert ("sales" in payload(browser.page)["visitor"]["looks"]) == is_seen


def test_the_pages_can_show_every_icon_and_color():
    shown = (Path(__file__).parents[1] / "web/src/components/agent.tsx").read_text()
    for start, names in (("const ICONS", ICONS), ("const COLORS", COLORS)):
        listed = shown.partition(start)[2].partition("\n}\n")[0]
        assert re.findall(r'^  "?([a-z-]+)"?: ', listed, re.M) == list(names)
