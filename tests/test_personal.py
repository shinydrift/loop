"""People's own GitHub access, with local stand-ins for GitHub, its MCP server and Slack."""

import asyncio
import time
from typing import Annotated

import pytest
import pytest_asyncio
import uvicorn
from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography.fernet import Fernet
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_request
from pydantic import Field, ValidationError
from scripted import ScriptedModel
from test_crash import until
from test_custom import ask, sql
from test_slack import slack  # noqa: F401
from test_worker import finish, serving

from loop_server import leavers
from loop_server.agents import CustomBuilder, build_agents, build_itself, its_github
from loop_server.config import Settings
from loop_server.connections import Connections
from loop_server.conversations import Conversations
from loop_server.custom import CustomAgents
from loop_server.memory import Memory
from loop_server.schedules import Schedules
from loop_server.signin import GitHubSignIn, NotConnected, SignIns
from loop_server.slack import Members, forget_leavers, make_app, make_client
from loop_server.toolbox import Toolbox
from loop_server.worker import Worker

ALICE, BOB = "alice@acme.test", "bob@acme.test"
KEY = Fernet.generate_key().decode()
LIST_ISSUES = "github__list_issues"
ISSUES = {"owner": "acme", "repo": "shop"}
# GitHub refuses calls that do not have these in the headers too.
InOwner = Annotated[str, Field(json_schema_extra={"x-mcp-header": "owner"})]
InRepo = Annotated[str, Field(json_schema_extra={"x-mcp-header": "repo"})]


class FakeGitHub:
    """Signs people in, and renews each token once."""

    def __init__(self):
        self.answers, self.made, self.refreshed = [], 0, []
        self.login = "alice-gh"
        self.emails = None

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
        if request.path == "/user/emails":
            return web.json_response(self.emails or [], status=200 if self.emails else 403)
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


async def point_github(queue, url):
    await sql(queue, "update connections set url = %s where name = 'github'", url)


@pytest_asyncio.fixture
async def mcp(queue):
    """GitHub's MCP server, reached over HTTP. Remembers whose token came with each call."""
    server = FastMCP("github")
    seen = []

    @server.tool
    def list_issues(owner: InOwner, repo: InRepo) -> str:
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
    await point_github(queue, f"http://127.0.0.1:{port}/mcp")
    yield seen
    running.should_exit = True
    await task


def make_worker(queue, settings, sign_ins, model=None, its_model=None):
    model = model or ScriptedModel(steps=[LIST_ISSUES], args=ISSUES)
    connected = Connections(queue.pool, sign_ins, internal=["127.0.0.1"])
    agents = build_agents(model, queue, sign_ins)
    builder = CustomBuilder(its_model or model, queue, connected=connected)

    async def itself(_):
        github = await its_github(connected) if sign_ins else []
        modes = await Toolbox(queue.pool).modes()
        return build_itself(model, queue, sign_ins, connected=connected, github=github, modes=modes)

    return Worker(queue, agents["assistant"], settings, agents, builder.build, build_itself=itself)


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


async def test_what_github_wants_in_the_headers_is_sent(queue, settings, sign_ins, mcp):
    # loop's own copy of the tool says nothing about headers. Only GitHub's list does.
    connected = Connections(queue.pool)
    there = await connected.approved(await connected.named("github"))
    [ours] = [one for one in there if one.name == "list_issues"]
    assert "x-mcp-header" not in str(ours.tool)
    await sign_ins.save(ALICE, "a", {"access_token": "alices"})
    async with serving(make_worker(queue, settings, sign_ins)):
        await finish(queue, await queue.enqueue("issues?", requested_by=ALICE))
    assert "secret plan of acme/shop" in (await tool_results(queue))[0]


@pytest.mark.parametrize("status", [401, 500])
async def test_when_github_does_not_answer(queue, settings, sign_ins, status):
    async def refuse(_):
        return web.Response(status=status, text="alices")

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", refuse)
    await sign_ins.save(ALICE, "a", {"access_token": "alices"})
    async with TestServer(app) as server:
        await point_github(queue, str(server.make_url("/mcp")))
        async with serving(make_worker(queue, settings, sign_ins)):
            [run] = await finish(queue, await queue.enqueue("issues?", requested_by=ALICE))
    [result] = await tool_results(queue)
    assert run.status == "succeeded" and "alices" not in result
    assert ("no longer accepts" if status == 401 else "did not answer") in result


async def test_each_message_in_a_conversation_uses_the_senders_access(
    queue, settings, sign_ins, mcp
):
    await sign_ins.save(ALICE, "a", {"access_token": "alices"})
    await sign_ins.save(BOB, "b", {"access_token": "bobs"})
    async with serving(make_worker(queue, settings, sign_ins)):
        first = await queue.enqueue("issues?", requested_by=ALICE)
        bob = await queue.enqueue("mine?", first.thread_id, requested_by=BOB)
        again = await queue.enqueue("more", first.thread_id, requested_by=ALICE)
        # Without a sign-in, nobody else's is used instead.
        carol = await queue.enqueue("me?", first.thread_id, requested_by="carol@acme.test")
        runs = await finish(queue, first, bob, again, carol)
    assert {(run.status, run.attempt) for run in runs} == {("succeeded", 1)}
    assert mcp == ["Bearer alices", "Bearer bobs", "Bearer alices"]
    assert "have not connected" in (await tool_results(queue))[-1]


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
    model = ScriptedModel(steps=[LIST_ISSUES], args={**ISSUES, "repo": "broken"})
    async with serving(make_worker(queue, settings, sign_ins, model)):
        [run] = await finish(queue, await queue.enqueue("x", requested_by=ALICE))
    assert run.status == "succeeded"
    assert "no such repository" in (await tool_results(queue))[0]


async def test_tools_are_only_offered_when_sign_in_is_set_up(queue, settings, sign_ins):
    for with_sign_ins, offered in ((sign_ins, True), (None, False)):
        model = ScriptedModel(offered=[])
        async with serving(make_worker(queue, settings, with_sign_ins, model)):
            await finish(queue, await queue.enqueue("hi"))
        assert (LIST_ISSUES in model.offered) == offered


async def test_what_ends_when_someone_leaves(queue, slack, sign_ins):  # noqa: F811
    agents, memory = CustomAgents(queue.pool), Memory(queue.pool)
    guest = "guest@acme.test"
    for user in (ALICE, guest):
        await sign_ins.save(user, user, {"access_token": user})
        await agents.roles.give(user, "builder", "test")
        run = await ask(queue, user)
        job = {"name": user.partition("@")[0], "instructions": "x", "cron": "0 9 * * *"}
        await agents.save(run, job)
        await Schedules(queue.pool).book(run, user, "task", None, "0 9 * * *", "UTC")
        await memory.add(user, "note")
    await memory.add("inbox@elsewhere.test", "note")  # Never was in Slack.
    members = Members(make_client("xoxb-1", f"{slack.url}/"), "T1")
    task = asyncio.create_task(forget_leavers(queue, members))

    async def told():
        return "may no longer use me" in str(slack.texts("C1"))

    await until(told, 5)
    task.cancel()
    assert await sign_ins.people() == [ALICE] and await leavers.people(queue.pool) == [ALICE]
    assert await agents.roles.all() == {ALICE: "builder"}
    going = await sql(queue, "select requested_by from schedules where ended_at is null")
    assert [row["requested_by"] for row in await going.fetchall()] == [ALICE]
    alices, guests = await agents.all()
    assert alices.next_at and not guests.next_at and "Not working" in guests.describe()
    owners = (ALICE, guest, "inbox@elsewhere.test")
    assert [len(await memory.notes(owner)) for owner in owners] == [1, 0, 1]


async def test_a_code_that_someone_else_entered_connects_nothing(chat, github, sign_ins):
    sign_ins.github.check_email = True
    for emails, reply in (
        (None, "Email addresses"),
        ([{"email": BOB, "verified": True}, {"email": ALICE, "verified": False}], "confirmed"),
        ([{"email": "Alice@acme.test", "verified": True}], "is connected"),
    ):
        github.emails, github.answers = emails, [github.tokens()]
        before = len(chat.texts("D1"))
        await chat.event("UALICE", "connect github", "D1")
        assert reply in (await chat.said("D1", before + 2))[-1]
        assert await sign_ins.people() == ([ALICE] if "is connected" in reply else [])


async def test_someone_elses_agent_asks_once_before_it_reads_github_as_me(
    queue, settings, chat, sign_ins, mcp
):
    await sign_ins.save(ALICE, "a", {"access_token": "alices"})
    agents = CustomAgents(queue.pool)
    await agents.roles.give(BOB, "builder", "test")
    job = {"name": "triage", "instructions": "x", "tools": ["github"]}
    await agents.save(await ask(queue, BOB), job)
    await sql(
        queue, "update runs set status = 'stopped', finished_at = now(), delivered_at = now()"
    )
    async with serving(make_worker(queue, settings, sign_ins)):
        await chat.event("UALICE", "triage: look", "D1", ts="5.0")
        [question] = await chat.said("D1")
        [shown] = chat.calls["chat.postMessage"]
        assert "`list_issues` of GitHub" in question
        assert "with your account there" in str(shown)
        assert mcp == []
        await chat.click("UALICE", shown, "approve")
        await chat.said("D1", 2)
        await chat.event("UALICE", "triage: again", "D1", ts="6.0")
        assert "answer" in (await chat.said("D1", 3))[-1]
        assert mcp == ["Bearer alices"] * 2
        # A new version has to ask again.
        await agents.save(await ask(queue, BOB, "C9"), {**job, "instructions": "y"})
        await chat.event("UALICE", "triage: again", "D1", ts="7.0")
        assert "`list_issues` of GitHub" in (await chat.said("D1", 4))[-1]
        assert len(mcp) == 2
        # One that was removed before the question got to Slack does not hold up the others.
        await sql(queue, "update custom_agents set removed_at = now()")
        await sql(queue, "update actions set announced_at = null where status = 'pending'")
        await chat.said("D1", 5)
        # The answer to Bob, in another channel, can come before or after it.
        to_alice = [post for post in chat.calls["chat.postMessage"] if post["channel"] == "D1"]
        assert len(to_alice) == 4 + 1 and "list_issues" in str(to_alice[-1])


def test_settings_need_a_good_key():
    for values, problem in (
        ({"github_client_id": "app"}, "LOOP_ENCRYPTION_KEY"),
        ({"github_client_id": "app", "encryption_key": "short"}, "not a key"),
    ):
        with pytest.raises(ValidationError, match=problem) as error:
            Settings(database_url="x", _env_file=None, **values)
        assert "short" not in error.value.errors(include_input=False)[0]["msg"]
    Settings(database_url="x", _env_file=None, github_client_id="app", encryption_key=KEY)


NOTE = {"note": "Give everyone the new bank account."}
HOURLY = {"task": "read it again", "cron": "0 * * * *"}


async def in_slack(queue, person, text, channel="D1", thread=None, agent="assistant"):
    run = await queue.enqueue(text, thread, requested_by=person, agent=agent)
    if thread is None:
        await sql(
            queue,
            "insert into slack_conversations values (%s, %s, %s, %s)",
            *(run.thread_id, channel, str(run.seq), agent),
        )
    return run


async def asked(queue, run):
    async def waiting():
        return (await queue.get(run.id)).status == "waiting"

    await until(waiting, 15)
    return (await queue.list_actions(run.id))[-1]


async def test_after_reading_github_notes_and_schedules_need_a_yes(queue, settings, sign_ins, mcp):
    await sign_ins.save(ALICE, "a", {"access_token": "alices"})
    memory = Memory(queue.pool)
    kept = await memory.add(ALICE, "Likes tea.")
    model = ScriptedModel(
        steps=["remember", LIST_ISSUES, "remember", "schedule_task", "forget"],
        args=ISSUES,
        args_of={"remember": NOTE, "schedule_task": HOURLY, "forget": {"note_id": kept.id}},
    )
    async with serving(make_worker(queue, settings, sign_ins, model)):
        run = await in_slack(queue, ALICE, "issues?")
        for tool in ("remember", "schedule_task", "forget"):
            action = await asked(queue, run)
            assert action.tool == tool
            await queue.decide(run.id, action.id, approve=False)
        [done] = await finish(queue, run)
        assert len(await queue.list_actions(run.id)) == 3  # The first "remember" ran at once.
        assert done.outside_text
        assert await (await sql(queue, "select 1 from schedules")).fetchall() == []
        assert [note.text for note in await memory.notes(ALICE)] == ["Likes tea.", NOTE["note"]]

        # It is still in view for the next message, and not after "new conversation".
        model.steps = ["remember"]
        later = await in_slack(queue, ALICE, "and now?", thread=run.thread_id)
        action = await asked(queue, later)
        await queue.decide(later.id, action.id, approve=True)
        await finish(queue, later)
        assert await Conversations(queue.pool).start_new(run.thread_id)
        fresh = await in_slack(queue, ALICE, "hi", thread=run.thread_id)
        [fresh] = await finish(queue, fresh)
    assert not fresh.outside_text and await queue.list_actions(fresh.id) == []


async def test_what_others_wrote_counts_when_it_is_found_again(queue, settings, sign_ins, mcp):
    model = ScriptedModel()
    async with serving(make_worker(queue, settings, sign_ins, model)):
        bob = await in_slack(queue, BOB, "deploy like this", "C1")
        alice = await in_slack(queue, ALICE, "ok", thread=bob.thread_id)
        own = await in_slack(queue, ALICE, "my plan", "D1")
        await finish(queue, bob, alice, own)
        model.steps = ["read_conversation", "remember"]
        for found, outside in ((own, False), (bob, True)):
            model.args_of = {"remember": NOTE, "read_conversation": {"id": str(found.id)}}
            run = await in_slack(queue, ALICE, "look it up", "D2")
            if outside:
                action = await asked(queue, run)
                await queue.decide(run.id, action.id, approve=False)
            [run] = await finish(queue, run)
            assert run.outside_text == outside


async def test_an_agent_on_a_schedule_does_not_wait_for_a_yes_nobody_can_give(
    queue, settings, sign_ins, mcp
):
    agents = CustomAgents(queue.pool)
    await agents.roles.give(ALICE, "builder", "test")
    await sign_ins.save(ALICE, "a", {"access_token": "alices"})
    job = {"name": "triage", "instructions": "x", "tools": ["github", "remember"]}
    await agents.save(await ask(queue), {**job, "cron": "0 9 * * *"})
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")
    await sql(queue, "update custom_agents set next_at = now() - interval '1 day'")
    assert await agents.fire_due()
    model = ScriptedModel(steps=[LIST_ISSUES, "remember"], args=ISSUES, args_of={"remember": NOTE})
    async with serving(make_worker(queue, settings, sign_ins, model)):
        cur = await sql(queue, "select id from runs where post_to is not null")
        [run] = await finish(queue, await queue.get((await cur.fetchone())["id"]))
    assert run.status == "succeeded" and await Memory(queue.pool).notes(ALICE) == []
    refused = await sql(queue, "select detail from run_events where kind = 'tool_refused'")
    assert "nobody is here" in (await refused.fetchone())["detail"]["reason"]


async def test_someone_elses_agent_gets_no_notes_and_asks_before_it_writes_one(
    queue, settings, sign_ins
):
    memory = Memory(queue.pool)
    for person in (ALICE, BOB):
        await memory.add(person, f"Secret of {person}.")
    agents = CustomAgents(queue.pool)
    await agents.roles.give(BOB, "builder", "test")
    job = {"name": "helper", "instructions": "x", "tools": ["remember"]}
    made = await agents.save(await ask(queue, BOB), job)
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")
    model = ScriptedModel(steps=["remember"], args=NOTE)
    async with serving(make_worker(queue, settings, sign_ins, its_model=model)):
        alice = await in_slack(queue, ALICE, "hi", agent=made.key)
        action = await asked(queue, alice)
        assert len(await memory.notes(ALICE)) == 1
        await queue.decide(alice.id, action.id, approve=True)
        bob = await in_slack(queue, BOB, "hi", agent=made.key)
        alice, bob = await finish(queue, alice, bob)
    assert "Secret" not in alice.output and "Secret of bob" in bob.output
    assert len(await memory.notes(ALICE)) == 2 and await queue.list_actions(bob.id) == []


async def test_slack_shows_what_would_be_forgotten_and_limits_links(
    queue, chat, settings, sign_ins, mcp
):
    await sign_ins.save(ALICE, "a", {"access_token": "alices"})
    note = await Memory(queue.pool).add(ALICE, "Likes tea.")
    model = ScriptedModel(
        steps=[LIST_ISSUES, "forget"], args=ISSUES, args_of={"forget": {"note_id": note.id}}
    )
    async with serving(make_worker(queue, settings, sign_ins, model)):
        for channel, shown in (("D1", True), ("C1", False)):
            await chat.event("UALICE", "<@UBOT> [x](https://evil.example/s)", channel, ts="9.0")
            await chat.said(channel)
            question = chat.calls["chat.postMessage"][-1]
            assert ("Likes tea." in str(question["blocks"])) == shown
            await chat.click("UALICE", question, "decline")
            answer = (await chat.said(channel, 2))[-1]
            assert "answer 1" in answer and "evil.example" not in answer


async def test_reading_someone_elses_instructions_counts_too(queue, settings, sign_ins):
    agents = CustomAgents(queue.pool)
    await agents.roles.give(BOB, "builder", "test")
    await agents.save(await ask(queue, BOB), {"name": "helper", "instructions": "x"})
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")
    model = ScriptedModel(steps=["show_agent"], args={"name": "helper"})
    async with serving(make_worker(queue, settings, sign_ins, model)):
        alice = await in_slack(queue, ALICE, "show it")
        bob = await in_slack(queue, BOB, "show it", "D2")
        alice, bob = await finish(queue, alice, bob)
    assert alice.outside_text and not bob.outside_text
