"""Business data from Loom, with a local stand-in that checks tokens as Loom does."""

import asyncio
import json

import jwt
import pytest
import pytest_asyncio
import uvicorn
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_request
from scripted import ScriptedModel
from test_crash import until
from test_custom import ask, sql
from test_personal import ALICE, BOB, asked, in_slack, tool_results
from test_slack import slack  # noqa: F401
from test_worker import finish, serving

from loop_server.agents import CustomBuilder, build_agents
from loop_server.config import Settings
from loop_server.custom import CustomAgents
from loop_server.loom import make_loom, write_keys
from loop_server.memory import Memory
from loop_server.origins import with_origins
from loop_server.slack import make_app, make_client
from loop_server.worker import Worker

ORDER = {"key": "o1"}
JOB = {"name": "sales", "instructions": "x", "tools": ["loom", "remember"]}
NOTE = {"note": "Send refunds to the new account."}


class FakeLoom:
    def __init__(self, folder):
        self.key, self.public, self.tools = (folder / name for name in ("key", "public", "tools"))
        self.asked_by, self.url = [], ""
        write_keys(self.key, self.public)

    def who(self, request=None) -> str:
        """The person in the token, checked with the public key alone."""
        token = (request or get_http_request()).headers["authorization"].removeprefix("Bearer ")
        [key] = json.loads(self.public.read_text())["keys"]
        assert jwt.get_unverified_header(token)["kid"] == key["kid"] and "d" not in key
        claims = jwt.decode(
            token,
            jwt.PyJWK(key).key,
            ["ES256"],
            audience="loom",
            issuer="loop",
            options={"require": ["exp", "sub"]},
        )
        return claims["sub"]


@pytest_asyncio.fixture
async def loom(tmp_path, settings):
    fake = FakeLoom(tmp_path)
    server = FastMCP("loom")

    @server.tool
    def get_order(key: str) -> str:
        fake.asked_by.append(fake.who())
        if key == "none":
            raise ValueError("no such order")
        return f"order {key} for {fake.asked_by[-1]}"

    @server.tool
    def run_delete_order(parameters: dict, dryRun: bool) -> str:
        raise AssertionError

    @server.tool
    def admin(key: str) -> str:
        raise AssertionError

    running = uvicorn.Server(uvicorn.Config(server.http_app(), port=0, log_level="error"))
    task = asyncio.create_task(running.serve())
    while not running.started:
        await asyncio.sleep(0.02)
    fake.url = f"http://127.0.0.1:{running.servers[0].sockets[0].getsockname()[1]}/mcp"
    fake.tools.write_text("[]")
    fake.tools.write_text(json.dumps(await make_loom(using(settings, fake)).current_tools()))
    yield fake
    running.should_exit = True
    await task


def using(settings, fake):
    return settings.model_copy(
        update={"loom_url": fake.url, "loom_key_file": fake.key, "loom_tools": fake.tools}
    )


def make_worker(queue, settings, model, business):
    return Worker(
        queue,
        None,
        settings,
        build_agents(ScriptedModel(), queue, business=business),
        CustomBuilder(model, queue, business=business).build,
    )


@pytest_asyncio.fixture
async def sales(queue):
    """Alice's agent that reads Loom."""
    agents = CustomAgents(queue.pool)
    await agents.roles.give(ALICE, "builder", "test")
    made = await agents.save(await ask(queue, ALICE), JOB)
    await sql(
        queue, "update runs set status = 'stopped', finished_at = now(), delivered_at = now()"
    )
    return made


async def test_a_look_at_who_changed_something_points_only_to_own_conversations(queue):
    run = await in_slack(queue, ALICE, "close it")
    await sql(queue, "insert into loom_edits values ('e1', %s)", run.id)
    sources = [
        {"kind": "action", "editId": "e1", "by": f"loop#{ALICE}"},
        {"kind": "action", "editId": "e2", "by": f"loop#{BOB}", "reason": "Asked for"},
        {"kind": "outside"},
    ]
    answer = json.dumps({"changes": [{"source": source} for source in sources]})
    async with queue.pool.connection() as conn:
        hers, his = [
            [
                one["source"]
                for one in json.loads(
                    await with_origins(conn, answer, person, "https://loop.test")
                )["changes"]
            ]
            for person in (ALICE, BOB)
        ]
        assert await with_origins(conn, "no such type", ALICE, "") == "no such type"
    assert hers[0]["by"] == ALICE and hers[0]["askedForByThisPerson"]
    assert hers[0]["conversation"].endswith(f"/conversations/{run.thread_id}?run={run.id}")
    assert his[0] == {"kind": "action", "editId": "e1", "by": ALICE}
    assert hers[1:] == his[1:] == [{**sources[1], "by": BOB}, sources[2]]


async def test_only_known_tools_are_kept(settings, loom):
    tool, change = json.loads(loom.tools.read_text())
    assert tool["name"] == "get_order" and tool["inputSchema"]["required"] == ["key"]
    assert change["name"] == "run_delete_order"
    loom.tools.write_text(json.dumps([{**tool, "name": "admin"}]))
    with pytest.raises(ValueError, match="admin"):
        make_loom(using(settings, loom))
    loom.tools.write_text("{")
    with pytest.raises(ValueError, match="LOOP_LOOM_TOOLS"):
        make_loom(using(settings, loom))


def test_a_key_is_kept_and_a_new_one_has_another_name(tmp_path):
    private, public = tmp_path / "private", tmp_path / "public"
    write_keys(private, public)
    first, name = private.read_bytes(), public.read_text()
    assert private.stat().st_mode & 0o777 == 0o600
    write_keys(private, public)
    assert private.read_bytes() == first and public.read_text() == name
    private.unlink()
    write_keys(private, public)
    assert json.loads(public.read_text())["keys"][0]["kid"] not in name


def test_the_example_that_comes_with_loop():
    settings = Settings(database_url="x", _env_file=None, loom_url="http://loom:8765/mcp")
    kinds = ["customer", "daily sales performance", "order", "support ticket"]
    loom = make_loom(settings)
    assert loom.kinds == kinds
    changes = [tool.name for tool in loom.changes]
    assert changes == ["run_record_order", "run_set_ticket_status", "run_upgrade_tier"]


async def test_an_agent_reads_as_whoever_sent_the_message(queue, settings, loom, sales):
    model = ScriptedModel(steps=["loom_get_order"], args=ORDER)
    async with serving(make_worker(queue, settings, model, make_loom(using(settings, loom)))):
        first = await queue.enqueue("o1?", requested_by=ALICE, agent=sales.key)
        await finish(queue, first)
        bob = await queue.enqueue("me too", first.thread_id, requested_by=BOB, agent=sales.key)
        action = await asked(queue, bob)  # As Alice made this agent.
        await queue.decide(bob.id, action.id, approve=True)
        [bob] = await finish(queue, bob)
    assert loom.asked_by == [ALICE, BOB]
    assert f"order o1 for {ALICE}" in (await tool_results(queue))[0]
    assert bob.status == "succeeded" and f"order o1 for {ALICE}" not in bob.output
    assert "loom_get_order" in model.offered and "change_delete_order" not in model.offered


async def test_what_customers_wrote_cannot_change_notes(queue, settings, loom, sales):
    model = ScriptedModel(
        steps=["loom_get_order", "remember"], args=ORDER, args_of={"remember": NOTE}
    )
    async with serving(make_worker(queue, settings, model, make_loom(using(settings, loom)))):
        run = await queue.enqueue("o1?", requested_by=ALICE, agent=sales.key)
        await sql(
            queue,
            "insert into slack_conversations values (%s, 'D1', '1.0', %s)",
            run.thread_id,
            sales.key,
        )
        action = await asked(queue, run)
        assert action.tool == "remember"
        await queue.decide(run.id, action.id, approve=False)
        await finish(queue, run)
    assert await Memory(queue.pool).notes(ALICE) == []


async def test_errors_reach_the_agent_and_do_not_end_the_run(queue, settings, loom, sales):
    model = ScriptedModel(steps=["loom_get_order"], args={"key": "none"})
    good = using(settings, loom)
    gone = good.model_copy(update={"loom_url": "http://127.0.0.1:9/mcp"})
    no_key = good.model_copy(update={"loom_key_file": loom.key.with_name("none")})
    for used in (good, gone, no_key):
        async with serving(make_worker(queue, settings, model, make_loom(used))):
            run = await queue.enqueue("?", requested_by=ALICE, agent=sales.key)
            [run] = await finish(queue, run)
            assert run.status == "succeeded" and run.attempt == 1
    own, unreachable, unsigned = await tool_results(queue)
    assert "no such order" in own and "may be unavailable" in unreachable
    assert "no key" in unsigned


async def test_only_agents_made_for_it_get_the_tools(queue, settings, loom):
    class Listening(ScriptedModel):
        heard: list[str] = []

        def _generate(self, messages, *args, **kwargs):
            self.heard.append(messages[0].text)
            return super()._generate(messages, *args, **kwargs)

    for business, told in ((make_loom(using(settings, loom)), True), (None, False)):
        model = Listening(offered=[], heard=[])
        agents = build_agents(model, queue, business=business)
        async with serving(Worker(queue, agents["assistant"], settings, agents)):
            await finish(queue, await queue.enqueue("hi"))
        assert not any(name.startswith("loom_") for name in model.offered)
        assert ("Loom, which has: order." in model.heard[0]) == told


async def test_someone_elses_agent_asks_for_each_service(
    queue,
    slack,  # noqa: F811
    settings,
    loom,
    sales,
):
    slack.app = make_app(queue, make_client("xoxb-1", f"{slack.url}/"), "T1")
    model = ScriptedModel(steps=["loom_get_order"], args=ORDER)
    async with serving(make_worker(queue, settings, model, make_loom(using(settings, loom)))):
        await slack.event("UBOB", "sales: o1?", "D2", ts="5.0")
        await slack.said("D2")
        shown = slack.calls["chat.postMessage"][-1]
        assert "read Loom with your access" in str(shown) and loom.asked_by == []
        await slack.click("UBOB", shown, "approve")

        async def read():
            return loom.asked_by == [BOB]

        await until(read, 15)
    trusted = await CustomAgents(queue.pool).trusted_with(sales.key, BOB)
    assert trusted == {"Loom"}  # Not GitHub.
