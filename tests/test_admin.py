"""What admins change for everyone by asking loop, and changes to an agent besides what it does."""

import asyncio
from dataclasses import replace

import pytest
from scripted import ScriptedModel
from test_asking import Teller
from test_custom import DAILY, ask, for_email, sql
from test_custom import JOB as HAIKU
from test_email import EMAIL, FakeMailbox, rows
from test_skills import folder, make_worker, results, say, shared, write  # noqa: F401
from test_slack import slack  # noqa: F401
from test_worker import finish, serving

from loop_server.admin import Admin
from loop_server.custom import CustomAgents
from loop_server.email import EmailWatcher
from loop_server.skills import Skills

ADA, ALICE, BOB = "ada@acme.test", "alice@acme.test", "bob@acme.test"
ME = FakeMailbox.address
TONE = {"name": "tone", "description": "How we write.", "text": "Be brief.\nBe kind."}


@pytest.fixture
def shared(folder, queue):  # noqa: F811
    return Skills(folder, queue.pool)


@pytest.fixture
def settings(settings):
    return settings.model_copy(update={"max_day_usd": 500, "max_person_day_usd": 500})


@pytest.fixture
async def agents(queue, shared):  # noqa: F811
    agents = CustomAgents(queue.pool, shared)
    await agents.roles.give(ADA, "admin", "test")
    await agents.roles.give(ALICE, "builder", "test")
    return agents


@pytest.fixture
def change(queue, settings, shared):  # noqa: F811
    """Has loop call a tool for a person who approves. Returns what they saw and the result."""

    async def change(person, tool, meanwhile=None, **args):
        async with serving(make_worker(queue, settings, Teller(steps=[tool], args=args), shared)):
            run = await queue.get(await ask(queue, person))
            shown = None
            while (now := await queue.get(run.id)).status in ("queued", "running"):
                await asyncio.sleep(0.02)
            if now.status not in ("succeeded", "failed"):
                [action] = await queue.list_actions(run.id)
                shown = action.preview["text"]
                if meanwhile:
                    await meanwhile()
                await queue.decide(run.id, action.id, True, decided_by=person)
                [*_, now] = await finish(queue, run)
            assert now.status == "succeeded", now.error
        query = "select detail from run_events where kind = 'tool_finished' and run_id = %s"
        rows = await (await sql(queue, query, run.id)).fetchall()
        return shown, rows[0]["detail"]["result"] if rows else now.output

    return change


async def test_an_admin_writes_edits_and_removes_a_skill(queue, settings, agents, shared, change):
    shown, _ = await change(ADA, "save_skill", **TONE)
    assert "New skill tone" in shown and "Be kind." in shown and "have it: none yet" in shown
    made = await agents.save(await ask(queue, ALICE), {**HAIKU, "skills": ["tone"]})
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")

    shown, _ = await change(ADA, "save_skill", **{**TONE, "text": "Be brief.\nBe exact."})
    assert "-Be kind." in shown and "+Be exact." in shown and "Be brief." not in shown
    assert "have it: haiku" in shown
    model = Teller(steps=["open_skill"], args={"name": "tone"}, seen=[])
    async with serving(make_worker(queue, settings, model, shared)):
        await say(queue, made.key)
    assert "- tone: How we write." in model.seen[0]
    assert (await results(queue))[-1] == "Be brief.\nBe exact."

    shown, done = await change(ADA, "remove_skill", name="tone")
    assert "is gone" in shown and "have it: haiku" in shown and done == "Removed."
    assert "tone" not in (await shared.current()).names()
    async with serving(make_worker(queue, settings, model, shared)):
        await say(queue, made.key)
    assert "cannot be used right now" in (await results(queue))[-1]


async def test_a_written_skill_goes_before_the_servers_until_it_is_removed(agents, change, shared):
    new = {"name": "updates", "description": "How to write updates.", "text": "Begin with risk."}
    shown, _ = await change(ADA, "save_skill", **new)
    assert "-Begin with the result." in shown and "+Begin with risk." in shown
    assert (await shared.current()).load("updates").text == "Begin with risk."
    shown, _ = await change(ADA, "remove_skill", name="updates")
    assert "goes back to how it is in the server's folder" in shown
    assert (await shared.current()).load("updates").text == "Begin with the result."
    shown, refused = await change(ADA, "remove_skill", name="updates")
    assert shown is None and "server's folder" in refused


@pytest.mark.parametrize(
    ("tool", "args", "reason"),
    [
        ("save_skill", {**TONE, "name": "Bad Name"}, "lower-case"),
        ("save_skill", {**TONE, "text": "x" * 20_001}, "20000"),
        ("save_skill", {**TONE, "text": " "}, "1 to"),
        ("save_skill", {**TONE, "description": ""}, "description"),
        ("remove_skill", {"name": "nope"}, "There is no skill"),
        ("change_loop", {}, "Give wishes"),
        ("change_loop", {"wishes": "x" * 4_001}, "4000"),
        ("change_loop", {"skills": ["nope"]}, "No such skill"),
    ],
)
async def test_what_an_admin_cannot_save(agents, change, tool, args, reason):
    shown, refused = await change(ADA, tool, **args)
    assert shown is None and reason in refused


@pytest.mark.parametrize(
    ("tool", "args"),
    [("save_skill", TONE), ("remove_skill", {"name": "tone"}), ("change_loop", {"wishes": "x"})],
)
async def test_only_admins_can(queue, agents, change, tool, args):
    shown, refused = await change(ALICE, tool, **args)
    assert shown is None and "Only an admin" in refused and ADA in refused


async def test_what_changed_while_they_were_asked_is_not_overwritten(agents, change, shared, queue):
    async def someone_else():
        await sql(
            queue,
            "insert into skill_versions (name, description, text, saved_by) values "
            "('tone', 'Other.', 'Other.', 'x@acme.test')",
        )

    _, result = await change(ADA, "save_skill", someone_else, **TONE)
    assert "changed since they were asked" in result
    assert (await shared.current()).load("tone").text == "Other."

    async def lose_role():
        await agents.roles.give(ADA, "member", "test")

    _, result = await change(ADA, "save_skill", lose_role, **TONE)
    assert "Only an admin" in result


async def test_wishes_and_skills_for_loop_reach_everyone(queue, settings, agents, shared, change):
    shown, _ = await change(ADA, "change_loop", wishes="Answer in French.", skills=["refunds"])
    assert "+Answer in French." in shown and "Skills: none → refunds" in shown
    model = Teller(steps=["open_skill"], args={"name": "refunds"}, seen=[])
    async with serving(make_worker(queue, settings, model, shared)):
        await say(queue, "assistant")
    assert "Answer in French." in model.seen[0] and "- refunds: How" in model.seen[0]
    assert (await results(queue))[-1] == "Ask Ann first."

    # What is left out stays, and an empty list or text clears.
    shown, _ = await change(ADA, "change_loop", skills=[])
    assert "Wishes" not in shown and "Skills: refunds → none" in shown
    _, shows = await change(BOB, "show_loop")
    assert "Skills: none" in shows and "Answer in French." in shows


async def test_the_setting_counts_until_an_admin_changes_it(queue, agents, shared):
    itself = await Admin(queue.pool, shared, ["updates"]).itself()
    assert (itself.wishes, itself.skills) == ("", ["updates"])


async def test_a_skill_from_someone_else_counts_like_their_instructions(
    queue, settings, agents, shared, change
):
    await change(ADA, "save_skill", **TONE)
    build = make_worker(queue, settings, ScriptedModel(), shared).build_custom
    with_it = await agents.save(await ask(queue, ALICE), {**HAIKU, "skills": ["tone", "updates"]})
    plain = await agents.save(
        await ask(queue, ALICE), {**HAIKU, "name": "plain", "skills": ["updates"]}
    )
    assert not (await build(with_it.key, ALICE)).is_own
    assert (await build(plain.key, ALICE)).is_own


async def test_the_email_agent_uses_a_skill(queue, settings, agents, shared, change):
    mailbox = FakeMailbox()
    await for_email(queue, ME)
    inbox = EmailWatcher(queue, mailbox)
    await inbox.take_new()
    args = {"name": "email", "instructions": "Reply.", "watch_inbox": True, "skills": ["updates"]}
    await agents.save(await ask(queue, ME), args)
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")
    # Others see only that there is one.
    shown, _ = await change(
        ADA, "save_skill", name="updates", description="How to write updates.", text="Be brief."
    )
    assert "have it: 1 for email" in shown and ME not in shown
    mailbox.inbox.append(EMAIL)
    await inbox.take_new()
    model = Teller(
        steps=["open_skill", "write_draft"],
        args_of={"open_skill": {"name": "updates"}, "write_draft": {"body": "Ten."}},
        seen=[],
        offered=[],
    )
    async with serving(make_worker(queue, settings, model, shared)):
        [row] = await rows(queue)
        await finish(queue, await queue.get(row["run_id"]))
    assert "- updates: How" in model.seen[0] and "rules above" in model.seen[0]
    assert "Be brief." in await results(queue)
    files = {"ls", "read_file", "write_file", "edit_file", "glob", "grep"}
    assert set(model.offered) - files == {"write_draft", "skip_email", "open_skill"}
    assert await inbox.file_draft() and mailbox.drafts == {"m1": "Ten."}


async def test_a_paused_email_agent_leaves_new_email_alone(queue, agents, change):
    mailbox = FakeMailbox()
    await for_email(queue, ME)
    inbox = EmailWatcher(queue, mailbox)
    await inbox.take_new()
    # Its owner needs no role, and nobody else can.
    shown, refused = await change(ADA, "change_agent", name="email", pause=True)
    assert shown is None and "no agent with that name" in refused
    shown, done = await change(ME, "change_agent", name="email", pause=True)
    assert "stops until" in shown and done == "Done."
    mailbox.inbox.append(EMAIL)
    await inbox.take_new()
    await change(ME, "change_agent", name="email", pause=False)
    await inbox.take_new()
    assert await rows(queue) == []
    mailbox.inbox.append(replace(EMAIL, message_id="m2"))
    await inbox.take_new()
    assert [row["message_id"] for row in await rows(queue)] == ["m2"]


async def test_a_paused_agent_does_not_run_on_its_schedule(queue, agents, change):
    made = await agents.save(await ask(queue, ALICE), DAILY)
    await change(ALICE, "change_agent", name="haiku", pause=True)
    await sql(queue, "update custom_agents set next_at = now() - interval '1 hour'")
    assert not await agents.fire_due()
    paused = await agents.named("haiku")
    assert paused.paused and "Paused" in paused.describe()
    # A change does not start it again.
    await agents.save(await ask(queue, ALICE), {**DAILY, "instructions": "Shorter."})
    assert (await agents.named("haiku")).paused
    await sql(queue, "update custom_agents set next_at = now() - interval '1 hour'")
    await change(ADA, "change_agent", name="haiku", pause=False)
    now = await agents.named("haiku")
    assert not now.paused and now.next_at == made.next_at
    assert not await agents.fire_due()  # The time it missed is not made up for.


async def test_a_paused_agent_says_so_in_slack(queue, settings, agents, shared, slack, change):  # noqa: F811
    await agents.save(await ask(queue, ALICE), HAIKU)
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")
    async with serving(make_worker(queue, settings, ScriptedModel(), shared)):
        await slack.event("UBOB", "<@UBOT> haiku: rain", "C1", ts="7.0")
        await slack.said("C1", 2)  # The first is about the run that was stopped above.
    await sql(queue, "update custom_agents set paused_at = now()")
    before = await (await sql(queue, "select count(*) as n from runs")).fetchone()
    await slack.event("UBOB", "<@UBOT> more", "C1", ts="9.0", thread_ts="7.0")
    assert "haiku is paused" in (await slack.said("C1", 3))[-1]
    assert before == await (await sql(queue, "select count(*) as n from runs")).fetchone()
    # Another agent can still take over there.
    await agents.save(await ask(queue, ALICE), {**HAIKU, "name": "poet"})
    await slack.event("UBOB", "<@UBOT> poet: more", "C1", ts="10.0", thread_ts="7.0")
    [run] = await (await sql(queue, "select agent from runs order by seq desc limit 1")).fetchall()
    assert run["agent"] == (await agents.named("poet")).key


async def test_rename_and_hand_over(queue, agents, change):
    made = await agents.save(await ask(queue, ALICE), HAIKU)
    for new, reason in (("Loud!", "lower-case"), ("loop", "taken"), ("haiku", "taken")):
        shown, refused = await change(ALICE, "change_agent", name="haiku", new_name=new)
        assert shown is None and reason in refused
    shown, _ = await change(ALICE, "change_agent", name="haiku", new_name="poet")
    assert "gets the name poet" in shown
    now = await agents.named("poet")
    assert now.key == made.key and await agents.named("haiku") is None

    _, refused = await change(ALICE, "change_agent", name="poet", new_owner=BOB)
    assert "needs the builder or admin role" in refused
    await agents.roles.give(BOB, "builder", "test")
    _, refused = await change(BOB, "change_agent", name="poet", new_owner=BOB)
    assert "belongs to" in refused
    shown, _ = await change(ALICE, "change_agent", name="poet", new_owner=BOB)
    assert f"from {ALICE} to {BOB}" in shown
    assert (await agents.named("poet")).owner == BOB
    _, refused = await change(ALICE, "change_agent", name="poet", pause=True)
    assert "belongs to" in refused


async def test_an_earlier_version_comes_back_as_a_new_one(queue, agents, change):
    first = await agents.save(await ask(queue, ALICE), {**DAILY, "skills": ["updates"]})
    await agents.save(await ask(queue, ALICE, "C2"), {**HAIKU, "instructions": "Rhyme."})
    _, shown = await change(ALICE, "show_agent", name="haiku", version=1)
    assert "{braces}" in shown
    for number in (0, 2, 3):
        _, refused = await change(ALICE, "change_agent", name="haiku", version=number)
        assert "earlier version" in refused
    shown, _ = await change(ALICE, "change_agent", name="haiku", version=1)
    assert "-Rhyme." in shown and "Skills: none → updates" in shown
    now = await agents.named("haiku")
    assert (now.instructions, now.cron, now.skills) == (first.instructions, first.cron, ["updates"])
    assert now.version != first.version and now.channel == "C2"
    assert len(await agents.versions(now)) == 3


async def test_a_version_that_ran_as_someone_else_asks_them_again(queue, agents, change):
    await agents.save(await ask(queue, ALICE), DAILY)
    await agents.save(await ask(queue, ALICE), {**DAILY, "instructions": "Rhyme."})
    shown, done = await change(ADA, "change_agent", name="haiku", version=1)
    assert ALICE in done and "agree first" in done
    now = await agents.named("haiku")
    assert now.waits_for == ALICE and now.saved_by == ADA


async def test_one_change_for_each_call(queue, agents, change):
    await agents.save(await ask(queue, ALICE), HAIKU)
    for args in ({}, {"pause": True, "new_name": "poet"}):
        shown, refused = await change(ALICE, "change_agent", name="haiku", **args)
        assert shown is None and "exactly one" in refused
    _, refused = await change(ALICE, "change_agent", name="haiku", pause=False)
    assert "not paused" in refused
