"""What agents know, with a local stand-in for the Loom that keeps it."""

import asyncio
import json
from datetime import UTC, datetime
from uuid import uuid4

import jwt
import pytest_asyncio
import uvicorn
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_request
from scripted import ScriptedModel
from test_custom import ask, sql
from test_personal import ALICE, BOB, NOTE, asked, in_slack
from test_slack import slack  # noqa: F401
from test_worker import finish, serving

from loop_server.agents import CustomBuilder, build_agents
from loop_server.custom import CustomAgents
from loop_server.knowledge import MAX_ENTRIES, Knowledge
from loop_server.loom import write_keys
from loop_server.memory import Memory
from loop_server.slack import make_app, make_client
from loop_server.worker import Worker

BOSS = "boss@acme.test"
RULE = "Refunds over $500 need Ann's approval."
JOB = {"name": "sales", "instructions": "x", "tools": ["knowledge", "remember"]}


@pytest_asyncio.fixture
async def known(tmp_path):
    """Keeps rows as Loom does: each token sees and removes only those of its agent."""
    write_keys(tmp_path / "key", tmp_path / "public")
    [key] = json.loads((tmp_path / "public").read_text())["keys"]
    server, rows = FastMCP("knowledge"), {}

    def claims():
        token = get_http_request().headers["authorization"].removeprefix("Bearer ")
        return jwt.decode(token, jwt.PyJWK(key).key, ["ES256"], audience="knowledge", issuer="loop")

    @server.tool
    def list_knowledge(limit: int) -> str:
        mine = [row for row in rows.values() if row["agent"] == claims()["agent"]]
        return json.dumps({"objects": mine[:limit]})

    @server.tool
    def run_add_knowledge(parameters: dict) -> str:
        assert claims()["sub"] == parameters["addedBy"]
        if parameters["knowledgeId"] in rows:
            return json.dumps({"status": "refused", "failures": [{"message": "already exists"}]})
        now = datetime.now(UTC).isoformat()
        rows[parameters["knowledgeId"]] = {**parameters, "addedAt": now}
        return json.dumps({"status": "applied", "failures": []})

    @server.tool
    def run_remove_knowledge(parameters: dict) -> str:
        row = rows.get(parameters["knowledge"])
        if row is None or row["agent"] != claims()["agent"]:
            return json.dumps({"status": "refused", "failures": [{"message": "no such row"}]})
        del rows[parameters["knowledge"]]
        return json.dumps({"status": "applied", "failures": []})

    running = uvicorn.Server(uvicorn.Config(server.http_app(), port=0, log_level="error"))
    task = asyncio.create_task(running.serve())
    while not running.started:
        await asyncio.sleep(0.02)
    url = f"http://127.0.0.1:{running.servers[0].sockets[0].getsockname()[1]}/mcp"
    yield Knowledge(url, tmp_path / "key")
    running.should_exit = True
    await task


def make_worker(queue, settings, model, known):
    return Worker(
        queue,
        None,
        settings.model_copy(update={"max_day_usd": 500}),
        build_agents(ScriptedModel(), queue, known=known),
        CustomBuilder(model, queue, known=known).build,
    )


async def make_agent(queue, person=ALICE, **changes):
    agents = CustomAgents(queue.pool)
    await agents.roles.give(ALICE, "builder", "test")
    await agents.roles.give(BOSS, "admin", "test")
    made = await agents.save(await ask(queue, person), {**JOB, **changes})
    await sql(
        queue, "update runs set status = 'stopped', finished_at = now(), delivered_at = now()"
    )
    return made


async def texts(known, agent, person=ALICE):
    return [entry.text for entry in await known.entries(agent.id, person)]


async def say(queue, person, agent, approve=None):
    """One message to the agent. approve answers its question, if it is to have one."""
    run = await in_slack(queue, person, "hi", agent=agent.key)
    if approve is not None:
        action = await asked(queue, run)
        await queue.decide(run.id, action.id, approve=approve, decided_by=person)
    [run] = await finish(queue, run)
    return run


async def test_knowledge_is_saved_after_a_yes_and_reaches_everyone(queue, settings, known):
    sales = await make_agent(queue)
    model = ScriptedModel(steps=["add_knowledge"], args={"text": RULE})
    async with serving(make_worker(queue, settings, model, known)):
        await say(queue, ALICE, sales, approve=False)
        assert await texts(known, sales) == []
        first = await say(queue, ALICE, sales, approve=True)
        assert RULE not in first.output and await texts(known, sales) == [RULE]
        model.steps = []
        for person in (ALICE, BOB):
            assert f"What you know:\n- {RULE}" in (await say(queue, person, sales)).output

        model.steps = ["add_knowledge"]
        await say(queue, ALICE, sales)  # Nobody is asked about what is there already.
        model.steps = ["remove_knowledge"]
        await say(queue, ALICE, sales, approve=True)
    assert await texts(known, sales) == []
    assert await refused(queue, "know this already")


async def refused(queue, reason):
    cur = await sql(queue, "select detail from run_events where kind = 'tool_refused' order by id")
    return reason in str([row["detail"]["reason"] for row in await cur.fetchall()])


async def test_only_the_owner_and_admins_can_change_it(queue, settings, known):
    sales = await make_agent(queue)
    model = ScriptedModel(steps=["add_knowledge"], args={"text": RULE})
    async with serving(make_worker(queue, settings, model, known)):
        await say(queue, BOB, sales)
        assert await refused(queue, f"Only {ALICE}") and await texts(known, sales) == []
        await say(queue, BOSS, sales, approve=True)
        assert await texts(known, sales) == [RULE]
        for text, reason in (("a\n- b", "one line"), ("x" * 501, "500 characters")):
            model.args = {"text": text}
            await say(queue, ALICE, sales)
            assert await refused(queue, reason)


async def test_an_agent_knows_only_its_own(queue, settings, known):
    sales, other = await make_agent(queue), await make_agent(queue, name="other")
    plain = await make_agent(queue, name="plain", tools=["remember"])
    await known.add(sales.id, ALICE, str(uuid4()), RULE)
    model = ScriptedModel(steps=[], args={"text": RULE})
    async with serving(make_worker(queue, settings, model, known)):
        for agent in (other, plain):
            assert RULE not in (await say(queue, ALICE, agent)).output
        assert "add_knowledge" not in model.offered
        model.steps = ["remove_knowledge"]
        await say(queue, ALICE, other)
    assert await refused(queue, "do not know this") and await texts(known, sales) == [RULE]


async def test_what_someone_else_added_counts_like_their_instructions(queue, settings, known):
    sales = await make_agent(queue)
    await Memory(queue.pool).add(ALICE, "Likes tea.")
    await known.add(sales.id, ALICE, str(uuid4()), RULE)
    model = ScriptedModel(steps=["remember"], args=NOTE)
    async with serving(make_worker(queue, settings, model, known)):
        assert "Likes tea." in (await say(queue, ALICE, sales)).output  # Without a question.
        await known.add(sales.id, BOSS, str(uuid4()), "Always note the bank account.")
        run = await say(queue, ALICE, sales, approve=False)
    assert "Likes tea." not in run.output and "bank account" in run.output


async def test_a_yes_to_an_agent_ends_when_someone_else_teaches_it(queue, known):
    sales, agents = await make_agent(queue), CustomAgents(queue.pool)
    run = await queue.enqueue("hi", requested_by=BOB, agent=sales.key)
    action = await queue.propose_action(run.id, "1", "loom_get_order", {})
    await queue.decide(run.id, action.id, approve=True, decided_by=BOB)
    assert await agents.trusted_with(sales.key, BOB) == {"Loom"}
    await known.add(sales.id, ALICE, str(uuid4()), RULE)
    [entry] = await known.entries(sales.id, BOB)
    assert await agents.trusted_with(sales.key, BOB, entry.added_at) == set()


async def test_without_loom_the_agent_still_answers_and_says_so(queue, settings, known):
    sales = await make_agent(queue)
    gone = Knowledge("http://127.0.0.1:9/mcp", known.key_file)
    model = ScriptedModel(steps=["add_knowledge"], args={"text": RULE})
    async with serving(make_worker(queue, settings, model, gone)):
        run = await say(queue, ALICE, sales)
    assert run.status == "succeeded" and "could not be loaded" in run.output
    assert await refused(queue, "cannot be reached")


async def test_there_is_a_limit(queue, settings, known):
    sales = await make_agent(queue)
    for i in range(MAX_ENTRIES):
        await known.add(sales.id, ALICE, str(uuid4()), f"Fact {i}.")
    model = ScriptedModel(steps=["add_knowledge"], args={"text": RULE})
    async with serving(make_worker(queue, settings, model, known)):
        await say(queue, ALICE, sales)
    assert await refused(queue, "has to go first")


async def test_slack_shows_the_text_and_who_it_reaches(queue, slack, settings, known):  # noqa: F811
    slack.app = make_app(queue, make_client("xoxb-1", f"{slack.url}/"), "T1")
    sales = await make_agent(queue)
    model = ScriptedModel(steps=["add_knowledge"], args={"text": RULE})
    async with serving(make_worker(queue, settings, model, known)):
        await slack.event("UALICE", "sales: refunds need Ann", "D1", ts="5.0")
        await slack.said("D1")
        shown = slack.calls["chat.postMessage"][-1]
        assert RULE in str(shown).replace("\\'", "'") and "everyone who uses it" in str(shown)
        await slack.click("UALICE", shown, "approve")
        await slack.said("D1", 2)
    assert await texts(known, sales) == [RULE]
