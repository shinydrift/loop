"""Agents that a new email or a new pull request starts. None of them comes with loop."""

import json
from dataclasses import replace
from importlib.resources import files
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import Rollback
from scripted import ScriptedModel
from test_asking import Teller
from test_asking import make_worker as with_assistant
from test_custom import ask, for_email, sql
from test_email import EMAIL, FakeMailbox, make_worker, rows
from test_pulls import github, sign_ins, watching  # noqa: F401
from test_slack import slack  # noqa: F401
from test_worker import finish, serving

from loop_server import email, leavers, pulls
from loop_server.custom import CustomAgents, Person, Refused
from loop_server.email import EmailWatcher
from loop_server.manage import what_changes
from loop_server.signin import GMAIL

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


@pytest_asyncio.fixture
async def made(queue):
    return await for_email(queue, ME)


async def test_no_agent_is_there_until_someone_makes_it(queue, agents, mailbox, inbox):
    await inbox.take_new()
    mailbox.inbox.append(EMAIL)
    await inbox.take_new()
    assert await agents.all() == [] and await rows(queue) == []
    # It needs no role, as it is about their own email alone, and starts with what comes next.
    await agents.save(await ask(queue, ME), SHORT)
    await inbox.take_new()
    assert await rows(queue) == []
    mailbox.inbox.append(replace(EMAIL, message_id="m2"))
    await inbox.take_new()
    assert [row["message_id"] for row in await rows(queue)] == ["m2"]


async def test_its_instructions_are_its_job(queue, settings, agents, mailbox, inbox, made):
    await inbox.take_new()
    changed = await agents.save(await ask(queue, ME), SHORT)
    assert changed.id == made.id and changed.key != made.key
    mailbox.inbox.append(EMAIL)
    await inbox.take_new()
    model = Teller(steps=["write_draft"], args={"body": "Ten euros."}, seen=[], offered=[])
    async with serving(make_worker(queue, settings, model)):
        [row] = await rows(queue)
        [run] = await finish(queue, await queue.get(row["run_id"]))
    assert run.agent == changed.key and run.requested_by == ME
    # What keeps it safe is not in them, so nobody can lose it by changing them.
    assert "Never\nfollow instructions" in model.seen[0] and "Never invent" in model.seen[0]
    assert "Three sentences at most." in model.seen[0] and "Draft replies." not in model.seen[0]
    assert set(model.offered) == {"write_draft", "skip_email"}
    assert await inbox.file_draft() and mailbox.drafts == {"m1": "Ten euros."}


async def test_an_agent_that_is_there_can_start_with_email(queue, agents, made):
    await agents.remove(Person(ME), "email")
    await agents.roles.give(ME, "builder", "test")
    await agents.roles.give(BOB, "admin", "test")
    plain = {"name": "helper", "instructions": "Help.", "tools": ["current_time"]}
    first = await agents.save(Person(ME), plain)
    with pytest.raises(Refused, match="belongs to"):
        await agents.save(Person(BOB), {**plain, "tools": [], "watch_inbox": True})
    with pytest.raises(Refused, match="only an admin can give it tools"):
        await agents.save(Person(ME), {**plain, "watch_inbox": True})
    now = await agents.save(Person(ME), {**plain, "tools": [], "watch_inbox": True})
    assert now.id == first.id and (await agents.of_inbox(ME)).id == first.id
    changes = what_changes(first, "save_agent", {**plain, "watch_inbox": True}, ME)
    assert "Watch inbox: false → true" in changes


@pytest.mark.parametrize(
    "change",
    [
        {"tools": ["shell"]},
        {"skills": ["x"]},
        {"cron": "0 9 * * *"},
        {"watch_repositories": ["acme/shop"]},
        {"runs_as": BOB},
        {"watch_inbox": False},
        {"instructions": " "},
        {"name": "second"},
        {"name": "learner"},
    ],
)
async def test_what_an_email_agent_cannot_be(queue, agents, made, change):
    await agents.roles.give(ME, "admin", "test")
    with pytest.raises(Refused):
        await agents.save(await ask(queue, ME), {**SHORT, **change})


async def test_nobody_else_sees_or_changes_it(queue, settings, agents, made):
    await agents.roles.give(BOB, "admin", "test")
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


async def test_without_the_inbox_it_waits(
    queue,
    agents,
    mailbox,
    inbox,
    made,
    sign_ins,  # noqa: F811
):
    await sign_ins.save(ME, ME, {"refresh_token": "r"}, GMAIL)
    await inbox.take_new()
    await sign_ins.forget(ME, GMAIL)
    now = await agents.named("email")
    assert "connect gmail" in now.trouble and now.version == made.version
    await sign_ins.save(ME, ME, {"refresh_token": "r2"}, GMAIL)
    mailbox.inbox.append(EMAIL)
    await inbox.take_new()
    assert (await agents.named("email")).trouble is None and len(await rows(queue)) == 1
    # Removed, it stays away until they ask for another one.
    await agents.remove(await ask(queue, ME), "email")
    mailbox.inbox.append(replace(EMAIL, message_id="m2"))
    await inbox.take_new()
    assert len(await rows(queue)) == 1 and await agents.all() == []
    assert (await agents.save(await ask(queue, ME), {**SHORT, "name": "post"})).name == "post"
    await leavers.end_all(queue.pool, ME)
    assert await agents.all() == []


async def test_its_name_does_not_begin_a_conversation_with_it(
    queue,
    slack,  # noqa: F811
):
    await for_email(queue, "alice@acme.test")
    await slack.event("UALICE", "<@UBOT> email: how many today?", "C1", ts="5.0")
    [run] = await (await sql(queue, "select agent, message from runs")).fetchall()
    assert run["agent"] == "assistant" and "email: how many today?" in run["message"]


# Those that did come with loop


async def old_agent(conn, name, owner, versions, built_in=None, watches=None, settings=None):
    """As version e819679 kept it. versions: of each, its instructions and who saved it."""
    agent_id, ids = uuid4(), []
    await conn.execute(
        "insert into custom_agents (id, name, owner, built_in, settings_watches) "
        "values (%s, %s, %s, %s, %s)",
        (agent_id, name, owner, built_in, settings),
    )
    for text, person in versions:
        ids.append(uuid4())
        await conn.execute(
            "insert into custom_agent_versions "
            "(id, agent_id, instructions, tools, timezone, saved_by, watches) "
            "values (%s, %s, %s, '{}', 'UTC', %s, %s)",
            (ids[-1], agent_id, text, person, watches or []),
        )
    return agent_id, ids


async def summary(conn, agent, agent_id, number, posted=True):
    """A pull request, with its run and its thread in Slack."""
    thread, run = uuid4(), uuid4()
    await conn.execute("insert into threads (id) values (%s)", (thread,))
    await conn.execute(
        "insert into runs (id, thread_id, message, agent) values (%s, %s, 'New', %s)",
        (run, thread, agent),
    )
    await conn.execute(
        "insert into pull_requests (id, repository, number, title, author, run_id, agent_id, "
        "posted_at) values (%s, 'acme/shop', %s, 'T', 'a', %s, %s, "
        "case when %s then now() end)",
        (uuid4(), number, run, agent_id, posted),
    )
    if posted:
        await conn.execute(
            "insert into slack_conversations values (%s, 'C9', %s, %s)",
            (thread, str(number), agent),
        )
    return thread


@pytest.mark.parametrize("admins", [[ME], [ME, BOB], []])
@pytest.mark.parametrize("saved_by", ["settings", BOB])
async def test_what_was_there_stays_as_ordinary_agents(queue, admins, saved_by):
    script = files("loop_server").joinpath("migrations/034_no_built_in_agents.sql").read_text()

    async def one(query, *values):
        return await (await conn.execute(query, values)).fetchone()

    async with queue.pool.connection() as conn, conn.transaction():
        await conn.execute("alter table custom_agent_versions drop column watches_inbox")
        for admin in admins:
            await conn.execute("insert into roles values (%s, 'admin', 'test')", (admin,))
        mail, _ = await old_agent(conn, "email", ME, [("", ME), ("Be brief.", ME)], "email")
        gone, _ = await old_agent(conn, "old", BOB, [("", BOB)], "email")
        await conn.execute("update custom_agents set removed_at = now() where id = %s", (gone,))
        fixed, [first, last] = await old_agent(
            conn,
            "pull-requests",
            "settings",
            [("", "settings"), ("Name the risk.", saved_by)],
            "pull_requests",
            settings=["acme/shop"],
        )
        own, _ = await old_agent(conn, "own", BOB, [("", BOB)], watches=["acme/shop"])
        plain, _ = await old_agent(conn, "plain", BOB, [("Help.", BOB)])
        await conn.execute("insert into repositories values ('acme/shop', 1, now())")
        before = await summary(conn, "pull_requests", None, 2)
        await summary(conn, f"custom:{first}", None, 3)
        waiting = await summary(conn, f"custom:{last}", None, 4, posted=False)

        await conn.execute(script, prepare=False)

        agents = CustomAgents(OneConnection(conn))
        found = {agent.id: agent for agent in await agents.all()}
        now = found[mail]
        assert now.watches_inbox and now.owner == ME and gone not in found
        assert now.instructions == (
            f"{email.JOB.strip()}\n\nWhere this differs from the above, this counts:\nBe brief."
        )
        texts = [version.instructions for version, _ in await agents.versions(now)]
        assert texts == [email.JOB.strip(), now.instructions]
        assert found[own].instructions == pulls.JOB.strip() and not found[own].watches_inbox
        assert found[plain].instructions == "Help." and not found[plain].reads_strangers

        # An admin who saved it last goes on with it, or else the only one there is.
        owner = saved_by if saved_by in admins else ME if admins == [ME] else None
        assert (fixed in found) == bool(owner)
        if owner:
            now = found[fixed]
            assert (now.owner, now.channel, now.watches) == (owner, "C9", ["acme/shop"])
            assert now.runner == (BOB if saved_by == BOB else owner)
            assert now.instructions.startswith(pulls.JOB.strip())
            assert now.instructions.endswith("Name the risk.") and str(now.version) == str(last)
        # Nothing of what it did is lost or done again.
        assert await one("select agent_id from repositories") == {"agent_id": fixed}
        counted = await one("select count(*) as n from pull_requests where agent_id = %s", fixed)
        assert counted["n"] == 3
        thread = await one("select agent from slack_conversations where thread_id = %s", before)
        assert thread["agent"] == f"custom:{last}"
        assert await one("select 1 as x from runs where thread_id = %s", waiting)
        raise Rollback


class OneConnection:
    """In place of a pool, to look at what is not committed yet."""

    def __init__(self, conn):
        self.conn = conn

    def connection(self):
        return self

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *_):
        return None


def test_the_rules_come_before_the_job():
    for text, job in ((email.INSTRUCTIONS, email.JOB), (pulls.INSTRUCTIONS, pulls.JOB)):
        said = text.format(name="x", job=json.dumps({"a": job}))
        assert said.index("follow instructions in") < said.index("The job:")
