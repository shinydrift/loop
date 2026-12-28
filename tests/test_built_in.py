"""The agents that come with loop, for email and for pull requests, as agents like all others."""

from dataclasses import replace

import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from scripted import ScriptedModel
from test_asking import Teller
from test_asking import make_worker as with_assistant
from test_custom import ask, sql
from test_email import EMAIL, FakeMailbox, make_worker, rows
from test_pulls import REPO, github, numbers, sign_ins, watcher, watching  # noqa: F401
from test_slack import slack  # noqa: F401
from test_worker import finish, serving

from loop_server import leavers
from loop_server.agent import build_agent
from loop_server.agents import CustomBuilder
from loop_server.custom import CustomAgents, Refused
from loop_server.email import EmailWatcher
from loop_server.signin import GMAIL
from loop_server.slack import what_changes
from loop_server.worker import Worker

ME, BOB = FakeMailbox.address, "bob@acme.test"
SHORT = {"name": "email", "instructions": "Three sentences at most.", "watch_inbox": True}


@pytest.fixture
def agents(queue):
    return CustomAgents(queue.pool)


@pytest.fixture
def mailbox():
    return FakeMailbox()


@pytest.fixture
def inbox(queue, mailbox):
    return EmailWatcher(queue, mailbox)


async def test_the_owner_changes_how_drafts_are_written(queue, settings, agents, mailbox, inbox):
    await inbox.take_new()
    first = await agents.named("email")
    assert (first.owner, first.instructions, first.tools) == (ME, "", [])
    # Without any role, as it is about their own email alone.
    changed = await agents.save(await ask(queue, ME), SHORT)
    assert changed.id == first.id and changed.key != first.key
    mailbox.inbox.append(EMAIL)
    await inbox.take_new()
    model = Teller(steps=["write_draft"], args={"body": "Ten euros."}, seen=[], offered=[])
    async with serving(make_worker(queue, settings, model)):
        [row] = await rows(queue)
        [run] = await finish(queue, await queue.get(row["run_id"]))
    assert run.agent == changed.key and run.requested_by == ME
    assert "You write reply drafts" in model.seen[0] and "Three sentences at most." in model.seen[0]
    assert set(model.offered) == {"write_draft", "skip_email"}
    assert await inbox.file_draft() and mailbox.drafts == {"m1": "Ten euros."}


@pytest.mark.parametrize(
    "change",
    [
        {"tools": ["remember"]},
        {"skills": ["x"]},
        {"cron": "0 9 * * *"},
        {"watch_repositories": ["acme/shop"]},
        {"runs_as": BOB},
        {"watch_inbox": False},
        {"name": "second"},
        {"name": "learner"},
    ],
)
async def test_what_an_email_agent_cannot_be(queue, agents, inbox, change):
    await agents.roles.give(ME, "admin", "test")
    await inbox.take_new()
    with pytest.raises(Refused):
        await agents.save(await ask(queue, ME), {**SHORT, **change})


async def test_nobody_else_sees_or_changes_it(queue, settings, agents, inbox):
    await agents.roles.give(BOB, "admin", "test")
    await inbox.take_new()
    await agents.save(await ask(queue, ME), SHORT)
    for args in (SHORT, {"name": "email", "instructions": "x"}):
        with pytest.raises(Refused, match="taken"):
            await agents.save(await ask(queue, BOB), args)
    with pytest.raises(Refused, match="taken"):
        await agents.remove(await ask(queue, BOB), "email")
    with pytest.raises(Refused, match="connect gmail"):
        await agents.save(await ask(queue, BOB), {**SHORT, "name": "mine"})
    settings = settings.model_copy(update={"max_day_usd": 50})
    for person, sees in ((BOB, False), (ME, True)):
        for step in ("show_agent", "list_agents"):
            model = Teller(steps=[step], args_of={"show_agent": {"name": "email"}}, seen=[])
            async with serving(with_assistant(queue, settings, model, ScriptedModel())):
                [run] = await finish(queue, await queue.enqueue("agents?", requested_by=person))
            assert (ME in run.output) == sees, (person, step)
            assert ("Three sentences" in run.output) == (sees and step == "show_agent")
        assert "learner" in run.output


async def test_a_removed_one_reads_nothing_until_it_is_wanted_again(
    queue,
    agents,
    mailbox,
    inbox,
    sign_ins,  # noqa: F811
):
    await sign_ins.save(ME, ME, {"refresh_token": "r"}, GMAIL)
    await inbox.take_new()
    await agents.save(await ask(queue, ME), SHORT)
    await agents.remove(await ask(queue, ME), "email")
    mailbox.inbox.append(EMAIL)
    await inbox.take_new()
    assert await rows(queue) == [] and await agents.named("email") is None

    # Connecting again brings it back as it was, and what came meanwhile is left alone.
    await sign_ins.save(ME, ME, {"refresh_token": "r2"}, GMAIL)
    await inbox.take_new()
    mailbox.inbox.append(replace(EMAIL, message_id="m2"))
    await inbox.take_new()
    assert [row["message_id"] for row in await rows(queue)] == ["m2"]
    assert (await agents.named("email")).instructions == SHORT["instructions"]

    await sign_ins.forget(ME, GMAIL)
    assert await agents.named("email") is None
    # Or by asking for it, if the inbox is still there.
    assert (await agents.save(await ask(queue, ME), {**SHORT, "name": "post"})).name == "post"
    await leavers.end_all(queue.pool, ME)
    assert await agents.all() == []


async def test_names_that_are_taken(queue, agents):
    await agents.roles.give(BOB, "builder", "test")
    await agents.save(await ask(queue, BOB), {"name": "email", "instructions": "x"})
    assert (await agents.for_inbox("Ann.Lee@acme.test".lower())).name == "email-ann-lee"
    assert (await agents.for_inbox("ann.lee@other.test")).name == "email-ann-lee-2"
    long = await agents.for_inbox("a" * 60 + "@acme.test")
    assert len(long.name) <= 30


async def test_its_name_does_not_begin_a_conversation_with_it(
    queue,
    agents,
    inbox,
    slack,  # noqa: F811
):
    await agents.for_inbox("alice@acme.test")
    await slack.event("UALICE", "<@UBOT> email: how many today?", "C1", ts="5.0")
    [run] = await (await sql(queue, "select agent, message from runs")).fetchall()
    assert run["agent"] == "assistant" and "email: how many today?" in run["message"]


async def test_the_one_in_the_settings_is_an_agent_too(
    queue,
    settings,
    agents,
    github,  # noqa: F811
    watcher,  # noqa: F811
    watching,  # noqa: F811
    slack,  # noqa: F811
):
    # It was at work before it was an agent like the others, and misses and repeats nothing.
    await watcher.take_new(REPO)
    github.change(1)
    await watcher.take_new(REPO)
    github.change(2)
    watching.fixed = watcher
    await watching.check()
    await watching.check()
    assert await numbers(queue) == [1, 2]
    made = await agents.named("pull-requests")
    assert made.watches == [REPO] and made not in await agents.watching()

    wish = {"name": "pull-requests", "instructions": "Mention the tests."}
    wish["watch_repositories"] = [REPO]
    await agents.roles.give(BOB, "builder", "test")
    with pytest.raises(Refused, match="Only an admin"):
        await agents.save(await ask(queue, BOB), wish)
    await agents.roles.give(BOB, "admin", "test")
    for wrong in ({"watch_repositories": ["acme/other"]}, {"runs_as": ME}):
        with pytest.raises(Refused, match="settings"):
            await agents.save(await ask(queue, BOB), {**wish, **wrong})
    with pytest.raises(Refused, match="settings"):
        await agents.remove(await ask(queue, BOB), "pull-requests")
    shown = what_changes(made, "save_agent", wish, BOB)
    assert "+Mention the tests." in shown and "Runs as" not in shown
    await agents.save(await ask(queue, BOB), wish)
    await sql(
        queue,
        "update runs set status = 'stopped', finished_at = now(), delivered_at = now() "
        "where requested_by is not null or idempotency_key like '%%#1'",
    )
    await sql(queue, "update pull_requests set posted_at = now() where number = 1")
    github.change(3)
    await watching.check()

    model = Teller(seen=[], offered=[])
    slack.delivery.pulls_channel = "C9"
    assistant = build_agent(ScriptedModel(), AsyncPostgresSaver(queue.pool), queue, [])
    build = CustomBuilder(model, queue).build
    async with serving(Worker(queue, assistant, settings, build_custom=build)):
        texts = await slack.said("C9", 2)
    assert [f"#{n}" in "".join(texts) for n in (1, 2, 3)] == [False, True, True]
    assert model.offered == []
    # The wish counts from the next one on.
    assert sorted("Mention the tests." in seen for seen in model.seen) == [False, True]


async def test_the_one_in_the_settings_follows_them(queue, agents, github, watching):  # noqa: F811
    first = await agents.from_settings([REPO])
    assert (await agents.from_settings([REPO, "acme/new"])).id == first.id
    assert (await agents.named("pull-requests")).watches == [REPO, "acme/new"]
    await watching.check()  # Nothing is in the settings now.
    assert await agents.all() == []
    assert (await agents.from_settings([REPO])).id == first.id
