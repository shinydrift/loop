"""Tools for the agents that strangers start, by an email or a pull request."""

import asyncio
from dataclasses import replace

import pytest
import pytest_asyncio
from test_asking import Teller
from test_connections import ADA, ALICE, BOB, add, connected, make_worker, tracker  # noqa: F401
from test_custom import ask, for_email, sql
from test_email import EMAIL, FakeMailbox, rows
from test_pulls import REPO, github, sign_ins, watching  # noqa: F401
from test_slack import slack  # noqa: F401
from test_worker import finish, serving

from loop_server import leavers
from loop_server.connections import kept
from loop_server.custom import CustomAgents, Refused
from loop_server.email import EmailWatcher
from loop_server.memory import Memory
from loop_server.offers import Offers

MAIL = {"name": "email", "instructions": "Look up tickets.", "watch_inbox": True}
PULLS = {"name": "pull-requests", "instructions": "Sum up.", "watch_repositories": [REPO]}
LIST, CREATE = "tracker__list_tickets", "tracker__create_ticket"
ARGS = {LIST: {"project": "shop"}, CREATE: {"title": "One"}, "write_draft": {"body": "Hello."}}


@pytest.fixture
def settings(settings):
    everything = {"max_day_usd": 500, "max_person_day_usd": 500, "max_outside_day_usd": 500}
    return settings.model_copy(update=everything)


@pytest_asyncio.fixture
async def agents(queue):
    agents = CustomAgents(queue.pool)
    await agents.roles.give(ADA, "admin", "test")
    await agents.roles.give(ALICE, "builder", "test")
    return agents


@pytest.fixture
def mailbox():
    mailbox = FakeMailbox()
    mailbox.address = ALICE
    return mailbox


@pytest_asyncio.fixture
async def inbox(queue, mailbox, agents):
    await for_email(queue, ALICE)
    watcher = EmailWatcher(queue, mailbox)
    await watcher.take_new()
    return watcher


async def give_tools(queue, agents, inbox, tools=("tracker",)):
    """As if Alice had agreed to an admin's suggestion."""
    made = await agents.save(
        await ask(queue, ALICE), {**MAIL, "tools": list(tools)}, granted=list(tools)
    )
    await clear(queue)
    return made


async def clear(queue):
    await sql(
        queue, "update runs set status = 'stopped', finished_at = now(), delivered_at = now()"
    )


async def an_email(queue, mailbox, inbox, **changes):
    mailbox.inbox.append(replace(EMAIL, **changes))
    await inbox.take_new()
    return await queue.get((await rows(queue))[-1]["run_id"])


async def question(slack, user, count=1):  # noqa: F811
    """The newest question that someone got as a direct message, once there are so many."""
    await slack.said(user, count)
    return [m for m in slack.calls["chat.postMessage"] if m["channel"] == user][-1]


async def results(queue, run):
    query = "select detail from run_events where run_id = %s and kind in "
    query += "('tool_finished', 'tool_failed', 'tool_refused') order by id"
    found = [row["detail"] for row in await (await sql(queue, query, run.id)).fetchall()]
    return [one.get("result") or one.get("reason") for one in found]


# Who gives them tools


async def test_only_an_admin_gives_them_tools(queue, agents, inbox, sign_ins):  # noqa: F811
    await sign_ins.save(ALICE, "a", {"access_token": "alices"})
    reviews = {**PULLS, "name": "reviews"}
    for args in (MAIL, reviews):
        wanted = {**args, "tools": ["github", "current_time"]}
        with pytest.raises(Refused, match="only an admin can give it tools.*ada@"):
            await agents.save(await ask(queue, ALICE), wanted)
    # An owner without that role can still change the rest, and drop a tool.
    await agents.roles.give(ALICE, "admin", "test")
    for args in (MAIL, reviews):
        await agents.save(await ask(queue, ALICE), {**args, "tools": ["github", "current_time"]})
    await agents.roles.give(ALICE, "builder", "test")
    for args in (MAIL, reviews):
        for tools in (["github", "current_time"], ["github"]):
            args = {**args, "tools": tools, "instructions": "Be brief."}
            made = await agents.save(await ask(queue, ALICE), args)
            assert made.tools == sorted(tools) and "github" in made.describe()
        with pytest.raises(Refused, match="only an admin"):
            await agents.save(await ask(queue, ALICE), {**args, "tools": ["current_time"]})
    # Nor by turning an agent that has tools into one of these.
    own = {"name": "own", "instructions": "x", "tools": ["documents"]}
    await agents.save(await ask(queue, ALICE), own)
    with pytest.raises(Refused, match="only an admin"):
        await agents.save(await ask(queue, ALICE), {**own, "watch_repositories": [REPO]})


async def test_the_question_warns_the_admin(
    queue,
    settings,
    agents,
    inbox,
    slack,  # noqa: F811
    sign_ins,  # noqa: F811
):
    await agents.roles.give(ALICE, "admin", "test")
    await sign_ins.save(ALICE, "a", {"access_token": "alices"})
    given = {
        "D1": ({**MAIL, "tools": ["github"]}, "anyone can send an email"),
        "D2": ({**PULLS, "tools": ["github"]}, "others write pull requests"),
        "D3": (PULLS, None),
    }
    for channel, (args, warned) in given.items():
        model = Teller(steps=["save_agent"], args=args, seen=[])
        async with serving(make_worker(queue, settings, model, None)):
            await slack.event("UALICE", "change it", channel, ts="5.0")
            await slack.said(channel)
        shown = str(slack.calls["chat.postMessage"][-1]["blocks"])
        assert ("Take care" in shown) == bool(warned) and (warned or "") in shown
        assert not warned or f"access of {ALICE}" in shown


# What they do with them


async def test_the_email_agent_asks_the_owner_directly(
    queue,
    settings,
    agents,
    mailbox,
    inbox,
    add,  # noqa: F811
    connected,  # noqa: F811
    tracker,  # noqa: F811
    slack,  # noqa: F811
):
    await add("key", on=("create_ticket",))
    await add_second(connected, "list_tickets", "always")
    await give_tools(queue, agents, inbox)
    await Memory(queue.pool).add(ALICE, "Signs as Al.")
    run = await an_email(queue, mailbox, inbox, subject="Prices <!channel>")
    assert run.requested_by == ALICE and run.outside_text
    model = Teller(steps=[LIST, CREATE, "write_draft"], args_of=ARGS, seen=[], offered=[])
    async with serving(make_worker(queue, settings, model, connected)):
        asked = await question(slack, "UALICE")
        shown = str(asked["blocks"])
        assert "ann@customer.example" in shown and '"Prices <!channel>"' in shown
        assert "email asks this" in shown and "Title: One" in shown and "After 4 hours" in shown
        assert "thread_ts" not in asked and not await inbox.file_draft()
        # Nobody else can answer it.
        assert "Only the person" in (await slack.click("UBOB", asked, "approve"))["text"]
        await slack.click("UALICE", asked, "approve")
        [*_, run] = await finish(queue, run)
    assert (await results(queue, run))[:2] == ["tickets of shop for alices", "made One"]
    assert await inbox.file_draft() and mailbox.drafts == {"m1": "Hello."}
    assert {LIST, CREATE, "write_draft", "skip_email"} <= set(model.offered)
    assert "never decides" in model.seen[0] and "Look up tickets." in model.seen[0]
    assert "Signs as Al." in model.seen[0]


async def add_second(connected, name, mode):  # noqa: F811
    made = await connected.named("tracker")
    offered = await connected.offered(made, ADA)
    await connected.switch(made, {name: {"tool": kept(offered[name]), "mode": mode}}, ADA)


@pytest.mark.parametrize("mode", ["at_once", "always"])
async def test_text_of_a_stranger_makes_a_tool_ask(
    queue,
    settings,
    agents,
    mailbox,
    inbox,
    add,  # noqa: F811
    connected,  # noqa: F811
    mode,
):
    await add("key", mode=mode)
    await give_tools(queue, agents, inbox)
    run = await an_email(queue, mailbox, inbox)
    model = Teller(steps=[LIST, "write_draft"], args_of=ARGS, seen=[])
    async with serving(make_worker(queue, settings, model, connected)):
        async with asyncio.timeout(15):
            while (now := await queue.get(run.id)).status in ("queued", "running"):
                await asyncio.sleep(0.02)
    assert now.status == ("waiting" if mode == "at_once" else "succeeded")


async def test_it_goes_on_without_an_answer(
    queue,
    settings,
    agents,
    mailbox,
    inbox,
    add,  # noqa: F811
    connected,  # noqa: F811
    tracker,  # noqa: F811
    slack,  # noqa: F811
):
    await add("key")
    await give_tools(queue, agents, inbox)
    run = await an_email(queue, mailbox, inbox)
    model = Teller(steps=[CREATE, "write_draft"], args_of=ARGS, seen=[])
    async with serving(make_worker(queue, settings, model, connected)):
        await slack.said("UALICE")
        await sql(queue, "update actions set created_at = now() - interval '3 hours'")
        assert await queue.expire_actions(72) == 0
        await sql(queue, "update actions set created_at = now() - interval '5 hours'")
        assert await queue.expire_actions(72) == 1
        await finish(queue, run)
    assert tracker.seen == [] and await inbox.file_draft()


async def test_nobody_in_slack_to_ask(
    queue,
    settings,
    agents,
    mailbox,
    add,  # noqa: F811
    connected,  # noqa: F811
    tracker,  # noqa: F811
    slack,  # noqa: F811
):
    await add("key")
    mailbox.address = "gone@acme.test"
    await for_email(queue, mailbox.address)
    inbox = EmailWatcher(queue, mailbox)
    await inbox.take_new()
    args = {**MAIL, "tools": ["tracker"]}
    await agents.save(await ask(queue, mailbox.address), args, granted=["tracker"])
    await clear(queue)
    run = await an_email(queue, mailbox, inbox)
    model = Teller(steps=[CREATE, "write_draft"], args_of=ARGS, seen=[])
    async with serving(make_worker(queue, settings, model, connected)):
        await finish(queue, run)
    assert tracker.seen == [] and await inbox.file_draft()


async def test_the_pull_request_agent_works_as_the_admin(
    queue,
    settings,
    agents,
    github,  # noqa: F811
    sign_ins,  # noqa: F811
    watching,  # noqa: F811
    add,  # noqa: F811
    connected,  # noqa: F811
    tracker,  # noqa: F811
    slack,  # noqa: F811
):
    await add("key")
    await agents.roles.give(BOB, "admin", "test")
    await sign_ins.save(BOB, "b", {"access_token": "bobs"})
    await agents.save(await ask(queue, BOB, "C9"), {**PULLS, "tools": ["tracker"]})
    await watching.check()
    await clear(queue)
    await Memory(queue.pool).add(BOB, "private note")
    github.change(1, title="Fix <https://evil.example|this>")
    await watching.check()
    [row] = await (await sql(queue, "select run_id from pull_requests")).fetchall()
    run = await queue.get(row["run_id"])
    assert run.requested_by == BOB and run.outside_text
    # It still counts as started by strangers.
    assert (await queue.spent_share(run.id))[0] == "outside"
    model = Teller(steps=[CREATE], args_of=ARGS, seen=[], offered=[])
    async with serving(make_worker(queue, settings, model, connected)):
        asked = await question(slack, "UBOB")
        assert f"{REPO} #1" in str(asked["blocks"]) and slack.texts("C9") == []
        await slack.click("UBOB", asked, "approve")
        [text] = await slack.said("C9")
    assert "made One" in text and tracker.seen == [("create", "One", "bobs")]
    assert "private note" not in "".join(model.seen)

    # Once Bob has left, it stops, as it has only Bob's access.
    await leavers.end_all(queue.pool, BOB)
    github.change(2)
    await watching.check()
    assert "connect github" in (await agents.named("pull-requests")).trouble
    assert len(await (await sql(queue, "select 1 from pull_requests")).fetchall()) == 1


# A change to the agent for someone else's email


@pytest.fixture
def do(queue, settings):
    """Has loop call a tool for a person who approves. Returns what they saw and the result."""

    async def do(asker, tool, meanwhile=None, **args):
        model = Teller(steps=[tool], args=args, seen=[])
        async with serving(make_worker(queue, settings, model, None)):
            run = await queue.enqueue("do it", requested_by=asker)
            async with asyncio.timeout(15):
                while (now := await queue.get(run.id)).status in ("queued", "running"):
                    await asyncio.sleep(0.02)
            shown = None
            if now.status == "waiting":
                [action] = await queue.list_actions(run.id)
                shown = action.preview["text"]
                if meanwhile:
                    await meanwhile()
                await queue.decide(run.id, action.id, True, decided_by=asker)
                await finish(queue, run)
        return shown, (await results(queue, run))[-1]

    return do


async def test_a_change_to_someone_elses_counts_once_they_agree(
    queue,
    agents,
    inbox,
    do,
    slack,  # noqa: F811
):
    await agents.save(await ask(queue, ALICE), {**MAIL, "instructions": "Never on Fridays."})
    await clear(queue)
    offer = {"person": ALICE, "instructions": "Check the time.", "tools": ["current_time"]}
    shown, result = await do(ADA, "offer_email_change", **offer)
    assert "Take care" in shown and "Check the time." in shown and "once they agree" in result
    # What Alice wanted from it stays private.
    assert "Fridays" not in shown + result
    [told] = await slack.said("UALICE")
    assert "ada@acme.test suggests" in told and "Show me the change" in told
    before = await agents.of_inbox(ALICE)
    assert before.tools == []

    _, result = await do(BOB, "answer_email_offer")
    assert "waits for them" in result

    async def replaced():
        await do_offer(queue, agents, tools=["run_python"])

    _, result = await do(ALICE, "answer_email_offer", meanwhile=replaced)
    assert "changed since" in result and (await agents.of_inbox(ALICE)).tools == []
    await do(ADA, "offer_email_change", **offer)
    shown, result = await do(ALICE, "answer_email_offer")
    assert "Tools: none → current_time" in shown and "+Check the time." in shown
    assert "ada@acme.test suggests" in shown and "Take care" in shown and "Saved" in result
    now = await agents.of_inbox(ALICE)
    assert now.tools == ["current_time"] and now.is_own(ALICE)
    assert now.instructions == "Never on Fridays.\nCheck the time."
    _, result = await do(ALICE, "answer_email_offer")
    assert "waits for them" in result


async def do_offer(queue, agents, asker=ADA, **args):
    return await Offers(agents).make(await ask(queue, asker), {"person": ALICE, **args})


async def test_what_cannot_be_suggested_or_accepted(queue, agents, inbox, do):
    for asker, args, reason in (
        (BOB, {"tools": ["github"]}, "Only an admin"),
        (ADA, {}, "what to add"),
        (ADA, {"tools": ["shell"]}, "No such tool"),
        (ADA, {"person": BOB, "tools": ["github"]}, "no agent for email"),
        (ADA, {"person": ADA, "tools": ["github"]}, "own agent"),
    ):
        with pytest.raises(Refused, match=reason):
            await do_offer(queue, agents, asker, **args)
    await do_offer(queue, agents, tools=["github"])
    await clear(queue)
    shown, _ = await do(ALICE, "answer_email_offer", agree=False)
    assert "stays as it is" in shown and (await agents.of_inbox(ALICE)).tools == []
    # Someone who lost the role cannot bring in tools through one that still waits.
    await do_offer(queue, agents, tools=["github"])
    await clear(queue)
    await agents.roles.give(ADA, "builder", "test")
    _, result = await do(ALICE, "answer_email_offer")
    assert "no longer an admin" in result and (await agents.of_inbox(ALICE)).tools == []
