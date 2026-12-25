"""People's own GitHub access, with local stand-ins for GitHub, its MCP server and Slack."""

import asyncio
import time

import pytest
import pytest_asyncio
import uvicorn
from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography.fernet import Fernet
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_request
from pydantic import ValidationError
from scripted import ScriptedModel
from test_crash import until
from test_custom import ask, sql
from test_slack import slack  # noqa: F401
from test_worker import finish, serving

from loop_server import services
from loop_server.agents import CustomBuilder, build_agents
from loop_server.config import Settings
from loop_server.custom import CustomAgents
from loop_server.signin import GitHubSignIn, NotConnected, SignIns
from loop_server.slack import Members, forget_leavers, make_app, make_client
from loop_server.worker import Worker

ALICE, BOB = "alice@acme.test", "bob@acme.test"
KEY = Fernet.generate_key().decode()
ISSUES = {"owner": "acme", "repo": "shop"}


class FakeGitHub:
    """Signs people in, and renews each token once."""

    def __init__(self):
        self.answers, self.made, self.refreshed = [], 0, []
        self.login = "alice-gh"

    def tokens(self, expires_in=28800):
        self.made += 1
        return {
            "access_token": f"token-{self.made}",
            "refresh_token": f"refresh-{self.made}",
            "expires_in": expires_in,
        }

    async def handle(self, request):
        if request.path == "/user":
            assert request.headers["Authorization"].startswith("Bearer token-")
            return web.json_response({"login": self.login})
        data = await request.post()
        assert data["client_id"] == "app"
        if request.path == "/login/device/code":
            return web.json_response(
                {
                    "device_code": "device",
                    "user_code": "WDJB-MJHT",
                    "verification_uri": "https://github.com/login/device",
                    "expires_in": 900,
                    "interval": 0.05,
                }
            )
        assert request.path == "/login/oauth/access_token"
        if data["grant_type"] == "refresh_token":
            if data["refresh_token"] in self.refreshed or data["refresh_token"] == "ended":
                return web.json_response({"error": "bad_refresh_token"})
            self.refreshed.append(data["refresh_token"])
            return web.json_response(self.tokens())
        assert data["device_code"] == "device"
        answer = self.answers.pop(0) if self.answers else "authorization_pending"
        return web.json_response({"error": answer} if isinstance(answer, str) else answer)


@pytest_asyncio.fixture
async def github():
    fake = FakeGitHub()
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", fake.handle)
    async with TestServer(app) as server:
        fake.url = str(server.make_url("")).rstrip("/")
        yield fake


@pytest.fixture
def sign_ins(queue, github):
    return SignIns(queue.pool, KEY, GitHubSignIn("app", github.url, github.url))


@pytest_asyncio.fixture
async def mcp(monkeypatch):
    """GitHub's MCP server, reached over HTTP. Remembers whose token came with each call."""
    server = FastMCP("github")
    seen = []

    @server.tool
    def list_issues(owner: str, repo: str) -> str:
        token = get_http_request().headers["authorization"]
        seen.append(token)
        if repo == "broken":
            raise ValueError("no such repository")
        return f"secret plan of {owner}/{repo} for {token}"

    config = uvicorn.Config(server.http_app(), port=0, log_level="error")
    running = uvicorn.Server(config)
    task = asyncio.create_task(running.serve())
    while not running.started:
        await asyncio.sleep(0.02)
    port = running.servers[0].sockets[0].getsockname()[1]
    real = services.github_tools
    url = f"http://127.0.0.1:{port}/mcp"
    monkeypatch.setattr(services, "github_tools", lambda pool, signs: real(pool, signs, url))
    yield seen
    running.should_exit = True
    await task


def make_worker(queue, settings, sign_ins, model=None, its_model=None):
    model = model or ScriptedModel(steps=["list_issues"], args=ISSUES)
    agents = build_agents(model, queue, sign_ins)
    builder = CustomBuilder(its_model or model, queue, sign_ins)
    return Worker(queue, agents["assistant"], settings, agents, builder.build)


async def tool_results(queue):
    cur = await sql(
        queue,
        "select detail from run_events where kind in ('tool_finished', 'tool_failed') order by id",
    )
    return [row["detail"]["result"] for row in await cur.fetchall()]


@pytest_asyncio.fixture
async def chat(queue, slack, sign_ins):  # noqa: F811
    slack.app = make_app(queue, make_client("xoxb-1", f"{slack.url}/"), "T1", sign_ins)
    return slack


async def test_connecting_in_a_channel_keeps_the_code_private(queue, chat, github, sign_ins):
    github.answers = ["authorization_pending", github.tokens()]
    await chat.event("UALICE", "<@UBOT> Connect GitHub!", "C1", ts="5.0")
    code, done = await chat.said("UALICE", 2)
    assert "WDJB-MJHT" in code and "alice-gh is connected" in done
    assert "WDJB" not in str(chat.texts("C1")) and "direct message" in chat.texts("C1")[0]
    assert await sign_ins.token(ALICE) == "token-1"
    assert "token-1" not in str(chat.calls)
    stored = await (await sql(queue, "select * from sign_ins")).fetchall()
    assert stored[0]["account"] == "alice-gh" and b"token" not in bytes(stored[0]["secret"])
    assert await (await sql(queue, "select 1 from runs")).fetchall() == []  # No model saw it.

    await chat.event("UALICE", "disconnect github", "D1")
    assert "disconnected" in (await chat.said("D1"))[0]
    with pytest.raises(NotConnected, match="have not connected"):
        await sign_ins.token(ALICE)


async def test_disconnecting_gmail_leaves_github(chat, sign_ins):
    await sign_ins.save(ALICE, "alice-gh", {"access_token": "token-1"})
    await sign_ins.save(ALICE, ALICE, {"refresh_token": "r1"}, "gmail")
    await chat.event("UALICE", "disconnect gmail", "D1")
    assert "disconnected" in (await chat.said("D1"))[0]
    assert await sign_ins.inboxes() == {} and await sign_ins.token(ALICE) == "token-1"


async def test_a_sign_in_that_does_not_happen(chat, github, sign_ins):
    for answer, reply in (
        ("access_denied", "cancelled"),
        ("expired_token", "run out"),
        ("device_flow_disabled", "went wrong"),
    ):
        github.answers = [answer]
        before = len(chat.texts("D1"))
        await chat.event("UALICE", "connect github", "D1")
        assert reply in (await chat.said("D1", before + 2))[-1]
    # Disconnecting also drops a code that is still open.
    await chat.event("UALICE", "connect github", "D1")
    await chat.event("UALICE", "disconnect github", "D1")
    github.answers = [github.tokens()]
    await asyncio.sleep(0.3)
    assert await sign_ins.people() == []


async def test_guests_cannot_connect_and_a_server_without_sign_in_says_so(
    queue,
    chat,
    sign_ins,
):
    await chat.event("UGUEST", "connect github", "D2")
    assert "only full members" in (await chat.said("D2"))[0]
    chat.app = make_app(queue, make_client("xoxb-1", f"{chat.url}/"), "T1")
    await chat.event("UALICE", "connect github", "D1")
    assert "not set up" in (await chat.said("D1"))[0]


async def test_a_token_is_renewed_once_for_all_who_ask_at_the_same_time(github, sign_ins):
    await sign_ins.save(ALICE, "a", {**github.tokens(), "ends_at": time.time() + 60})
    tokens = await asyncio.gather(*(sign_ins.token(ALICE) for _ in range(4)))
    assert tokens == ["token-2"] * 4 and github.refreshed == ["refresh-1"]

    ended = {"access_token": "x", "refresh_token": "ended", "ends_at": time.time()}
    await sign_ins.save(ALICE, "a", ended)
    with pytest.raises(NotConnected, match="has ended"):
        await sign_ins.token(ALICE)
    assert await sign_ins.people() == []


async def test_a_stored_sign_in_needs_the_key_and_its_owner(queue, github, sign_ins):
    await sign_ins.save(ALICE, "a", github.tokens())
    await sql(
        queue,
        "insert into sign_ins select %s, service, account, secret, now() from sign_ins",
        BOB,
    )
    with pytest.raises(NotConnected):
        await sign_ins.token(BOB)
    new = Fernet.generate_key().decode()
    with pytest.raises(NotConnected):
        await SignIns(queue.pool, new, sign_ins.github).token(ALICE)
    assert await SignIns(queue.pool, f"{new}, {KEY}", sign_ins.github).token(ALICE) == "token-1"


async def test_each_person_gets_their_own_access(queue, settings, github, sign_ins, mcp):
    await sign_ins.save(ALICE, "a", {"access_token": "alices"})
    await sign_ins.save(BOB, "b", {"access_token": "bobs"})
    async with serving(make_worker(queue, settings, sign_ins)):
        for person in (ALICE, BOB, "carol@acme.test", None):
            await finish(queue, await queue.enqueue("issues?", requested_by=person))
    assert mcp == ["Bearer alices", "Bearer bobs"]
    alice, bob, carol, nobody = await tool_results(queue)
    assert "secret plan of acme/shop for Bearer alices" in alice and "bobs" in bob
    assert "have not connected GitHub" in carol and "only works in Slack" in nobody


async def test_a_conversation_with_someones_access_is_theirs(queue, settings, sign_ins, mcp):
    await sign_ins.save(ALICE, "a", {"access_token": "alices"})
    async with serving(make_worker(queue, settings, sign_ins)):
        first = await queue.enqueue("issues?", requested_by=ALICE)
        await finish(queue, first)
        bob = await queue.enqueue("repeat that", first.thread_id, requested_by=BOB)
        again = await queue.enqueue("more", first.thread_id, requested_by=ALICE)
        runs = await finish(queue, first, bob, again)
        # And one that others wrote in gets nobody's access.
        shared = await queue.enqueue("hi", requested_by=BOB)
        await finish(queue, shared)
        await finish(queue, await queue.enqueue("x", shared.thread_id, requested_by=ALICE))
    status = {run.id: (run.status, run.attempt, run.error) for run in runs}
    assert status[bob.id][:2] == ("failed", 1) and ALICE in status[bob.id][2]
    assert status[first.id][0] == "succeeded"
    assert mcp == ["Bearer alices"] * 2
    assert "Other people have written" in (await tool_results(queue))[-1]


async def test_custom_agents_and_schedules_use_the_right_persons_access(
    queue, settings, sign_ins, mcp
):
    agents = CustomAgents(queue.pool)
    for user, role in ((ALICE, "builder"), ("boss@acme.test", "admin")):
        await agents.roles.give(user, role, "test")
        await sign_ins.save(user, user, {"access_token": user})
    job = {"name": "triage", "instructions": "x", "tools": ["github"], "cron": "0 9 * * *"}
    made = await agents.save(await ask(queue), job)
    # When an admin changes Alice's agent, it no longer runs with Alice's access.
    await agents.save(await ask(queue, "boss@acme.test"), {**job, "instructions": "y"})
    plain = await agents.save(await ask(queue), {**job, "name": "plain", "tools": []})
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")
    await sql(
        queue, "update custom_agents set next_at = now() - interval '1 day' where name = 'triage'"
    )
    assert await agents.fire_due()
    async with serving(make_worker(queue, settings, sign_ins)):

        async def ran():
            return len(mcp) == 1

        await until(ran, 15)
        assert mcp == ["Bearer boss@acme.test"]
        await finish(queue, await queue.enqueue("go", requested_by=ALICE, agent=made.key))
        assert mcp[1:] == ["Bearer alice@acme.test"]
        await finish(queue, await queue.enqueue("go", requested_by=ALICE, agent=plain.key))
        assert len(mcp) == 2  # It was not given GitHub.


async def test_a_failing_service_does_not_end_the_run(queue, settings, sign_ins, mcp):
    await sign_ins.save(ALICE, "a", {"access_token": "alices"})
    model = ScriptedModel(steps=["list_issues"], args={**ISSUES, "repo": "broken"})
    async with serving(make_worker(queue, settings, sign_ins, model)):
        [run] = await finish(queue, await queue.enqueue("x", requested_by=ALICE))
    assert run.status == "succeeded"
    assert "no such repository" in (await tool_results(queue))[0]


async def test_tools_are_only_offered_when_sign_in_is_set_up(queue, settings, sign_ins):
    for with_sign_ins, offered in ((sign_ins, True), (None, False)):
        model = ScriptedModel(offered=[])
        async with serving(make_worker(queue, settings, with_sign_ins, model)):
            await finish(queue, await queue.enqueue("hi"))
        assert ("list_issues" in model.offered) == offered


async def test_a_leaver_loses_their_sign_in(slack, sign_ins):  # noqa: F811
    for user in (ALICE, "guest@acme.test"):
        await sign_ins.save(user, user, {"access_token": user})
    members = Members(make_client("xoxb-1", f"{slack.url}/"), "T1")
    task = asyncio.create_task(forget_leavers(members, sign_ins))

    async def gone():
        return await sign_ins.people() == [ALICE]

    await until(gone, 5)
    task.cancel()


def test_settings_need_a_good_key():
    for values, problem in (
        ({"github_client_id": "app"}, "LOOP_ENCRYPTION_KEY"),
        ({"github_client_id": "app", "encryption_key": "short"}, "not a key"),
    ):
        with pytest.raises(ValidationError, match=problem) as error:
            Settings(database_url="x", _env_file=None, **values)
        assert "short" not in error.value.errors(include_input=False)[0]["msg"]
    Settings(database_url="x", _env_file=None, github_client_id="app", encryption_key=KEY)
