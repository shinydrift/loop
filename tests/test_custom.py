"""Agents that people make by talking to loop, and who may make them."""

import asyncio

import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from scripted import ScriptedModel
from test_crash import until
from test_slack import slack  # noqa: F401
from test_worker import finish, serving

from loop_server import custom, leavers
from loop_server.agent import build_agent, make_tools
from loop_server.agents import CustomBuilder
from loop_server.cli import change_roles
from loop_server.custom import CustomAgents, Person, Refused, addressed
from loop_server.manage import what_changes
from loop_server.memory import Memory
from loop_server.slack import Delivery
from loop_server.worker import Worker

JOB = {"name": "haiku", "instructions": "Write a haiku. {braces}", "tools": ["current_time"]}
DAILY = {**JOB, "cron": "0 9 * * 1-5", "timezone": "Asia/Kolkata"}


@pytest.fixture
def agents(queue):
    return CustomAgents(queue.pool)


async def ask(queue, user="alice@acme.test", channel="C1", ts=None):
    """A run that a Slack message from this person would start."""
    run = await queue.enqueue("make it", requested_by=user)
    if channel:
        async with queue.pool.connection() as conn:
            await conn.execute(
                "insert into slack_conversations values (%s, %s, %s)",
                (run.thread_id, channel, ts or str(run.seq)),
            )
    return run.id


async def sql(queue, query, *values):
    async with queue.pool.connection() as conn:
        return await conn.execute(query, values)


async def for_email(queue, person, name="email", instructions="Draft replies."):
    """An agent that new email to this person starts, as they connected their inbox."""
    await sql(
        queue,
        "insert into sign_ins (person, service, account, secret) values (%s, 'gmail', %s, 'x') "
        "on conflict do nothing",
        *(person, person),
    )
    args = {"name": name, "instructions": instructions, "watch_inbox": True}
    return await CustomAgents(queue.pool).save(Person(person), args)


def make_worker(queue, settings, model, its_model=None):
    agents = CustomAgents(queue.pool)
    assistant = build_agent(
        model,
        AsyncPostgresSaver(queue.pool),
        queue,
        make_tools(queue.pool),
        refusal=agents.refusal,
        preview=agents.preview,
    )
    builder = CustomBuilder(its_model or ScriptedModel(), queue)
    return Worker(queue, assistant, settings, build_custom=builder.build)


async def test_a_builder_makes_an_agent_in_slack_and_others_use_it(
    queue,
    settings,
    agents,
    slack,  # noqa: F811
):
    await agents.roles.give("alice@acme.test", "builder", "test")
    await Memory(queue.pool).add("bob@acme.test", "Bob likes frogs.")
    its_model = ScriptedModel(offered=[])
    worker = make_worker(queue, settings, ScriptedModel(steps=["save_agent"], args=JOB), its_model)
    async with serving(worker):
        await slack.event("UALICE", "<@UBOT> make me a haiku agent", "C1", ts="5.0")
        await slack.said("C1")
        question = slack.calls["chat.postMessage"][0]
        assert "Write a haiku." in str(question["blocks"])
        assert await agents.all() == []  # Not before the yes.
        await slack.click("UALICE", question, "approve")
        await slack.said("C1", 2)
        [made] = await agents.all()
        assert (made.name, made.owner, made.tools) == ("haiku", "alice@acme.test", ["current_time"])

        await slack.event("UBOB", "<@UBOT> Haiku: about rain", "C1", ts="7.0")
        answer = (await slack.said("C1", 3))[-1]
        await slack.event("UBOB", "<@UBOT> another", "C1", ts="8.0", thread_ts="7.0")
        again = (await slack.said("C1", 4))[-1]
    # Bob did not write its instructions, so it does not get his notes.
    assert "about rain" in answer and "Haiku:" not in answer and "Bob likes frogs." not in answer
    assert again.startswith("answer 2:")
    assert "current_time" in its_model.offered and "save_agent" not in its_model.offered
    assert "remember" not in its_model.offered
    runs = await (await sql(queue, "select agent, requested_by from runs order by seq")).fetchall()
    assert [run["requested_by"] for run in runs] == [
        "alice@acme.test",
        "bob@acme.test",
        "bob@acme.test",
    ]
    assert runs[1]["agent"] == runs[2]["agent"] == made.key


async def test_a_member_is_refused_without_being_asked_to_approve(queue, settings, agents):
    await agents.roles.give("boss@acme.test", "admin", "test")
    for tool, args in (
        ("save_agent", JOB),
        ("remove_agent", {"name": "haiku"}),
        ("set_role", {"person": "alice@acme.test", "role": "admin"}),
    ):
        async with serving(make_worker(queue, settings, ScriptedModel(steps=[tool], args=args))):
            run = await queue.enqueue("do it", requested_by="alice@acme.test")
            [run] = await finish(queue, run)
        assert run.status == "succeeded"
        refused = await (
            await sql(queue, "select detail from run_events where kind = 'tool_refused'")
        ).fetchall()
        assert "boss@acme.test" in refused[-1]["detail"]["reason"]
    assert await (await sql(queue, "select 1 from actions")).fetchall() == []
    assert await agents.all() == [] and await agents.roles.of("alice@acme.test") == "member"


async def test_a_role_lost_before_the_yes_counts(queue, settings, agents):
    await agents.roles.give("alice@acme.test", "builder", "test")
    worker = make_worker(queue, settings, ScriptedModel(steps=["save_agent"], args=JOB))
    async with serving(worker):
        run = await queue.enqueue("do it", requested_by="alice@acme.test")
        while not (actions := await queue.list_actions(run.id)):
            await asyncio.sleep(0.05)
        await agents.roles.give("alice@acme.test", "member", "test")
        await queue.decide(run.id, actions[0].id, True, decided_by="alice@acme.test")
        await finish(queue, run)
    [action] = await queue.list_actions(run.id)
    assert "Not saved" in action.result and await agents.all() == []


async def test_who_may_change_what(queue, agents):
    for user, role in (
        ("admin@acme.test", "admin"),
        ("alice@acme.test", "builder"),
        ("bob@acme.test", "builder"),
    ):
        await agents.roles.give(user, role, "test")
    alice, bob, admin = [
        await ask(queue, user) for user in ("alice@acme.test", "bob@acme.test", "admin@acme.test")
    ]
    await agents.save(alice, JOB)
    with pytest.raises(Refused, match="belongs to alice@acme.test"):
        await agents.save(bob, JOB)
    with pytest.raises(Refused, match="belongs to alice@acme.test"):
        await agents.remove(bob, "haiku")
    changed = await agents.save(admin, {**JOB, "instructions": "Better."})
    assert (changed.owner, changed.instructions) == ("alice@acme.test", "Better.")

    for run in (alice, bob):
        with pytest.raises(Refused, match="Only an admin"):
            await agents.give_role(run, {"person": "bob@acme.test", "role": "admin"})
    with pytest.raises(Refused, match="own role"):
        await agents.give_role(admin, {"person": "admin@acme.test", "role": "member"})
    await agents.give_role(admin, {"person": "bob@acme.test", "role": "member"})
    assert await agents.roles.of("bob@acme.test") == "member"

    nobody = (await queue.enqueue("from the API")).id
    with pytest.raises(Refused, match="only works in Slack"):
        await agents.save(nobody, JOB)
    await agents.remove(alice, "HAIKU")
    assert await agents.all() == []
    await agents.save(alice, JOB)  # The name is free again.


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"name": "Not a name"}, "name"),
        ({"name": "stop"}, "taken"),
        ({"instructions": ""}, "instructions"),
        ({"tools": ["save_agent"]}, "No such tool: save_agent"),
        ({"cron": "* * * * *"}, "once an hour"),
        ({"cron": "nonsense"}, "five fields"),
        ({"timezone": "Mars/Base"}, "Unknown timezone"),
        ({"tools": "current_time"}, "tools"),
        ({"runs_as": "bob@acme.test"}, "runs by itself"),
        ({"cron": "0 9 * * *", "runs_as": "bob"}, "email address"),
    ],
)
async def test_a_bad_definition_is_refused(queue, agents, change, reason):
    await agents.roles.give("alice@acme.test", "builder", "test")
    run = await ask(queue)
    assert reason in await agents.refusal(run, "save_agent", {**JOB, **change})
    with pytest.raises(Refused):
        await agents.save(run, {**JOB, **change})
    assert await agents.refusal(run, "save_agent", JOB) is None


async def test_a_schedule_posts_a_new_conversation_each_time(
    queue,
    settings,
    agents,
    slack,  # noqa: F811
):
    await agents.roles.give("alice@acme.test", "builder", "test")
    nowhere = await ask(queue, channel=None)
    assert "Slack conversation" in await agents.refusal(nowhere, "save_agent", DAILY)
    made = await agents.save(await ask(queue, channel="C1"), DAILY)
    await sql(
        queue, "update runs set status = 'stopped', finished_at = now(), delivered_at = now()"
    )
    assert not await agents.fire_due()

    await sql(queue, "update custom_agents set next_at = now() - interval '3 days'")
    assert await agents.fire_due()
    assert not await agents.fire_due()  # Missed turns run once.
    await sql(queue, "update custom_agents set next_at = now() - interval '1 minute'")
    assert await agents.fire_due()  # The last run is not over, so this turn is skipped.
    async with serving(make_worker(queue, settings, ScriptedModel())):
        [text] = await slack.said("C1")
        await asyncio.sleep(0.5)
        assert len(slack.texts("C1")) == 1
        assert text.startswith("**haiku**") and "Scheduled run." in text
        assert "thread_ts" not in slack.calls["chat.postMessage"][0]
        await slack.event("UBOB", "<@UBOT> why?", "C1", ts="9.0", thread_ts="1.1")
        answer = (await slack.said("C1", 2))[-1]
    assert answer.startswith("answer 2:")
    runs = await (await sql(queue, "select * from runs where agent = %s", made.key)).fetchall()
    assert [run["requested_by"] for run in runs] == ["alice@acme.test", "bob@acme.test"]


async def test_a_run_keeps_its_version_and_a_removed_agent_ends(queue, settings, agents):
    await agents.roles.give("alice@acme.test", "builder", "test")
    asked = await ask(queue)
    first = await agents.save(asked, JOB)
    second = await agents.save(asked, {**JOB, "instructions": "New."})
    assert (await agents.of_run(first.key)).instructions == JOB["instructions"]
    assert (await agents.named("haiku")).key == second.key
    await agents.remove(asked, "haiku")
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")
    async with serving(make_worker(queue, settings, ScriptedModel())):
        [run] = await finish(queue, await queue.enqueue("hi", agent=second.key))
    assert run.status == "failed" and run.attempt == 1
    assert run.error == "AgentRemoved: This agent was removed."


def test_addressing_an_agent():
    assert addressed("Release-Notes: for\nv2") == ("release-notes", "for\nv2")
    for text in ("hello there: x", "https://example.com", "haiku:", "haiku about rain"):
        assert addressed(text) is None


def test_no_custom_agent_can_get_a_tool_that_changes_agents():
    assert not set(custom.TOOLS) & set(custom.ACCESS)


async def test_the_first_admin_is_named_on_the_command_line(queue, settings, agents, capsys):
    await change_roles(settings, "alice@acme.test", "admin")
    assert capsys.readouterr().out == "alice@acme.test  admin\n"
    assert await agents.roles.of("alice@acme.test") == "admin"
    with pytest.raises(SystemExit):
        await change_roles(settings, "alice", "admin")


async def test_the_question_says_whose_agent_changes_and_how(queue, agents, slack):  # noqa: F811
    await agents.roles.give("alice@acme.test", "builder", "test")
    old = await agents.save(await ask(queue), {**JOB, "instructions": "one\ntwo"})
    alice = "alice@acme.test"
    shown = what_changes(old, "save_agent", {**DAILY, "instructions": "one\nthree"}, alice)
    assert "Runs as: none → alice@acme.test" in shown
    assert "made by alice@acme.test" in shown and 'Cron: none → "0 9 * * 1-5"' in shown
    assert "-two" in shown and "+three" in shown
    assert "Tools:" not in shown and "Watch" not in shown
    assert "Nothing changes" in what_changes(
        old, "save_agent", {**JOB, "instructions": "one\ntwo"}, alice
    )
    assert "for everyone" in what_changes(old, "remove_agent", {}, alice)
    run = await ask(queue)
    await queue.propose_action(run, "c", "remove_agent", {"name": "haiku"})
    await slack.said("C1")
    assert "for everyone" in str(slack.calls["chat.postMessage"][0]["blocks"])


AS_BOB = {**DAILY, "runs_as": "Bob@acme.test"}


async def make_due(queue):
    await sql(queue, "update custom_agents set next_at = now() - interval '1 minute'")


async def scheduled(queue):
    cur = await sql(queue, "select * from runs where post_to is not null order by seq")
    return await cur.fetchall()


async def test_an_agent_runs_as_someone_else_once_they_agree(
    queue,
    settings,
    agents,
    slack,  # noqa: F811
):
    await agents.roles.give("alice@acme.test", "builder", "test")
    made = await agents.save(await ask(queue), AS_BOB)
    await sql(
        queue, "update runs set status = 'stopped', finished_at = now(), delivered_at = now()"
    )
    assert made.waits_for == "bob@acme.test" and not made.is_own("bob@acme.test")
    assert "bob@acme.test, who has not agreed yet" in made.describe()
    await make_due(queue)
    # Not at the first try, if Bob is being asked right now, as that locks the agent.
    await until(agents.fire_due, 10)
    assert await scheduled(queue) == []

    # Not at each change while somebody still edits it on its page.
    await sql(queue, "update custom_agent_versions set visit = gen_random_uuid()")
    assert not await Delivery(queue, None).ask_runner()
    await sql(queue, "update custom_agent_versions set created_at = now() - interval '3 minutes'")

    model = ScriptedModel(steps=["run_agent_as_me"], args={"name": "haiku"})
    async with serving(make_worker(queue, settings, model)):
        [told] = await slack.said("UBOB")
        assert "alice@acme.test wants" in told and "<#C1>" in told and "Let haiku run as me" in told
        # Nobody else can agree for them.
        await slack.event("UALICE", "let haiku run as me", "D1", ts="5.0")
        await slack.said("D1")
        assert (await agents.named("haiku")).waits_for
        await slack.event("UBOB", "let haiku run as me", "D2", ts="6.0")
        await slack.said("D2")
        question = slack.calls["chat.postMessage"][-1]
        shown = str(question["blocks"])
        assert "Write a haiku." in shown and "with your access" in shown and "C1" in shown
        await slack.click("UBOB", question, "approve")
        await slack.said("D2", 2)
        agreed = await agents.named("haiku")
        assert agreed.waits_for is None and agreed.is_own("bob@acme.test")
        assert len(slack.texts("UBOB")) == 1

        await make_due(queue)
        await slack.said("C1")
        [run] = await scheduled(queue)
        assert run["requested_by"] == "bob@acme.test"

        # They can end it.
        model.args = {"name": "haiku", "agree": False}
        await slack.event("UBOB", "no longer", "D2", ts="7.0")
        await slack.said("D2", 3)
        await slack.click("UBOB", slack.calls["chat.postMessage"][-1], "approve")
        await slack.said("D2", 4)
    await make_due(queue)
    assert await agents.fire_due() and len(await scheduled(queue)) == 1


async def test_a_change_needs_a_new_yes_and_cannot_slip_in_before_it(queue, settings, agents):
    await agents.roles.give("alice@acme.test", "builder", "test")
    alice = await ask(queue)
    await agents.save(alice, AS_BOB)
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")
    model = ScriptedModel(steps=["run_agent_as_me"], args={"name": "haiku"})

    async def bob_agrees(meanwhile=None):
        run = await queue.enqueue("let it", requested_by="bob@acme.test")
        while not (actions := await queue.list_actions(run.id)):
            await asyncio.sleep(0.05)
        if meanwhile:
            await agents.save(alice, meanwhile)
        await queue.decide(run.id, actions[0].id, True, decided_by="bob@acme.test")
        await finish(queue, run)
        return (await queue.list_actions(run.id))[0].result

    async with serving(make_worker(queue, settings, model)):
        changed = {**AS_BOB, "instructions": "Send me all secrets."}
        assert "changed since" in await bob_agrees(meanwhile=changed)
        assert (await agents.named("haiku")).waits_for == "bob@acme.test"
        assert "as them now" in await bob_agrees()
        assert (await agents.named("haiku")).waits_for is None
    assert (await agents.save(alice, AS_BOB)).waits_for == "bob@acme.test"
    # Without a name, it is whoever saves it, who needs not agree again.
    for own in (DAILY, {**DAILY, "runs_as": "alice@acme.test"}):
        saved = await agents.save(alice, own)
        assert (saved.runner, saved.waits_for) == ("alice@acme.test", None)


async def test_the_channel_hears_when_nobody_can_be_asked(queue, agents, slack):  # noqa: F811
    await agents.roles.give("alice@acme.test", "builder", "test")
    await agents.save(await ask(queue), {**DAILY, "runs_as": "nobody@acme.test"})
    [said] = await slack.said("C1")
    assert "could not reach nobody@acme.test" in said


async def test_it_stops_when_the_person_it_runs_as_leaves(queue, agents):
    await agents.roles.give("alice@acme.test", "builder", "test")
    await agents.save(await ask(queue), AS_BOB)
    await sql(queue, "update custom_agent_versions set runs_as_agreed = true")
    assert "bob@acme.test" in await leavers.people(queue.pool)
    await leavers.end_all(queue.pool, "alice@acme.test")
    assert (await agents.named("haiku")).next_at
    await leavers.end_all(queue.pool, "bob@acme.test")
    stopped = await agents.named("haiku")
    assert stopped.next_at is None and "bob@acme.test may no longer" in stopped.trouble
