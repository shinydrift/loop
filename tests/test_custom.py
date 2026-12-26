"""Agents that people make by talking to loop, and who may make them."""

import asyncio

import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from scripted import ScriptedModel
from test_slack import slack  # noqa: F401
from test_worker import finish, serving

from loop_server import custom
from loop_server.agent import build_agent, make_tools
from loop_server.agents import CustomBuilder
from loop_server.cli import change_roles
from loop_server.custom import CustomAgents, Refused, addressed
from loop_server.memory import Memory
from loop_server.slack import what_changes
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


def make_worker(queue, settings, model, its_model=None):
    refusal = CustomAgents(queue.pool).refusal
    saver = AsyncPostgresSaver(queue.pool)
    assistant = build_agent(model, saver, queue, make_tools(queue.pool), refusal=refusal)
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
    shown = what_changes(old, "save_agent", {**DAILY, "instructions": "one\nthree"})
    assert "made by alice@acme.test" in shown and 'Cron: none → "0 9 * * 1-5"' in shown
    assert "-two" in shown and "+three" in shown
    assert "Tools:" not in shown and "Watch" not in shown
    assert "Nothing changes" in what_changes(old, "save_agent", {**JOB, "instructions": "one\ntwo"})
    assert "for everyone" in what_changes(old, "remove_agent", {})
    run = await ask(queue)
    await queue.propose_action(run, "c", "remove_agent", {"name": "haiku"})
    await slack.said("C1")
    assert "for everyone" in str(slack.calls["chat.postMessage"][0]["blocks"])
