"""Dreaming: what is reread at night, what is suggested in the morning, and that a yes decides."""

import asyncio
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from scripted import ScriptedModel
from test_crash import until
from test_custom import DAILY, ask, sql
from test_custom import JOB as HAIKU
from test_knowledge import known  # noqa: F401
from test_slack import slack  # noqa: F401
from test_worker import finish, serving

from loop_server import leavers
from loop_server.admin import Admin
from loop_server.agents import CustomBuilder, build_agents
from loop_server.custom import CustomAgents, Refused
from loop_server.dreams import Dreams
from loop_server.memory import Memory
from loop_server.retention import delete_old
from loop_server.skills import Skills
from loop_server.slack import not_before_morning, suggestion_message
from loop_server.slack_threads import HEADING
from loop_server.suggestions import (
    ACCESS,
    MAX_SHOWN,
    MOST,
    TEAM_ACCESS,
    Suggestions,
    decide,
    edited,
    expire,
    of_night,
)
from loop_server.worker import Worker

ALICE, BOB, ADA = "alice@acme.test", "bob@acme.test", "ada@acme.test"
FROM = "From Alice (alice@acme.test, timezone Asia/Kolkata):\n"
WHY = "You asked twice for shorter lists."
NOTE = "Lists have at most five items."


@pytest.fixture(autouse=True)
def any_time_is_morning(monkeypatch):
    monkeypatch.setattr("loop_server.slack.MORNING", 0)


@pytest.fixture
def settings(settings):
    return settings.model_copy(
        update={"max_day_usd": 500, "max_person_day_usd": 500, "max_dream_usd": Decimal(50)}
    )


@pytest.fixture
def shared(queue, tmp_path):
    return Skills(tmp_path, queue.pool)


@pytest.fixture
async def agents(queue, shared):
    agents = CustomAgents(queue.pool, shared)
    await agents.roles.give(ADA, "admin", "test")
    await agents.roles.give(ALICE, "builder", "test")
    return agents


@pytest.fixture
def suggestions(queue, shared):
    return Suggestions(queue.pool, Admin(queue.pool, shared))


@pytest.fixture
def dreams(suggestions):
    return Dreams(suggestions)


def tomorrow(hour=0):
    """00:00 UTC is 05:30 in Kolkata."""
    day = datetime.now(UTC) + timedelta(days=1)
    return day.replace(hour=hour, minute=0, second=0, microsecond=0)


def make_worker(queue, settings, model, shared, known=None, looks_at_clock=False):  # noqa: F811
    built = build_agents(model, queue, shared=shared, known=known)
    worker = Worker(
        queue, built["assistant"], settings, built, CustomBuilder(model, queue, known=known).build
    )
    worker.suggestions = Suggestions(queue.pool, Admin(queue.pool, shared), known)
    # Most tests say when it is night. Without this, those that run between midnight and 18:30 UTC
    # get a second dream, of the night that has just been in Kolkata.
    if not looks_at_clock:
        worker._tidied_at = time.monotonic()
    return worker


async def wrote(queue, text, person=ALICE, channel="D1", answer="ok", others="", **run):
    """A message in Slack that was answered."""
    made = await queue.enqueue(
        f"{FROM}{text}{others}", None, None, person, others_wrote=bool(others)
    )
    ts = f"{made.seq}.0"
    await sql(
        queue, "insert into slack_conversations values (%s, %s, %s)", made.thread_id, channel, ts
    )
    key = f"slack:{channel}:{ts}"
    values = {"idempotency_key": key, "status": "succeeded", "output": answer, **run}
    names = ", ".join(f"{name} = %s" for name in values)
    await sql(
        queue,
        f"update runs set finished_at = now(), delivered_at = now(), {names} where id = %s",
        *(*values.values(), made.id),
    )
    return made


async def dreaming(queue, agent="dreamer"):
    query = "select id from runs where agent = %s order by seq"
    return [await queue.get(row["id"]) for row in await (await sql(queue, query, agent)).fetchall()]


async def night(queue):
    [run] = await dreaming(queue)
    async with queue.pool.connection() as conn:
        return await of_night(conn, run.id)


async def results(queue):
    query = "select detail from run_events where kind = 'tool_finished' order by id"
    return [row["detail"]["result"] for row in await (await sql(queue, query)).fetchall()]


async def dream(queue, settings, dreams, shared, *steps, known=None):  # noqa: F811
    """One night, with these calls. Returns what was suggested."""
    [source] = await (
        await sql(queue, "select id from runs where idempotency_key like 'slack:%%' limit 1")
    ).fetchall()
    model = ScriptedModel(steps=[name for name, _ in steps])
    common = {"why": WHY, "conversation": str(source["id"])}
    model.args_of.update({name: args | common for name, args in steps})
    async with serving(make_worker(queue, settings, model, shared, known)):
        assert await dreams.queue_dreams(tomorrow()) == 1
        [run] = await finish(queue, *await dreaming(queue))
    assert run.status == "succeeded", run.error
    return await night(queue)


async def answered(queue, settings, shared, one, known=None):  # noqa: F811
    """Approve it, and wait for what becomes of it."""
    assert await decide(queue.pool, one.id, one.person, True)
    worker = make_worker(queue, settings, ScriptedModel(), shared, known)
    assert await worker.suggestions.save_next()
    return next(now for now in await night(queue) if now.id == one.id)


async def test_a_suggestion_arrives_in_the_morning_and_counts_only_after_a_yes(
    queue,
    settings,
    slack,  # noqa: F811
    shared,
    agents,
    dreams,  # noqa: F811
):
    model, memory = ScriptedModel(), Memory(queue.pool)
    async with serving(make_worker(queue, settings, model, shared)):
        await slack.event("UALICE", "a shorter list please", ts="5.0")
        await slack.said("D1", 1)
        [asked] = await (await sql(queue, "select * from runs")).fetchall()
        model.steps = [["suggest_note", "suggest_new_skill"], "suggest_new_skill"]
        common = {"why": WHY, "conversation": str(asked["id"])}
        model.args_of["suggest_note"] = {"text": NOTE, **common}
        model.args_of["suggest_new_skill"] = {
            **{"name": "x", "description": "x", "text": "x"},
            **common,
        }
        await dreams.queue_dreams(tomorrow())
        [run] = await finish(queue, *await dreaming(queue))
        assert "a shorter list please" in run.message and set(model.offered) >= set(ACCESS)
        await slack.said("UALICE", 1)
        [message] = [m for m in slack.calls["chat.postMessage"] if m["channel"] == "UALICE"]
        text = str(message["blocks"])
        assert "1 suggestion " in message["text"] and NOTE in text and WHY in text
        assert "https://slack.test/D1/5.0" in text
        # Alice is no admin, so nobody was asked about a skill.
        assert any("Only admins" in result for result in await results(queue))
        assert await memory.notes(ALICE) == []

        refused = await slack.click("UBOB", message, "suggestion_approve")
        assert refused["response_type"] == "ephemeral"
        assert await memory.notes(ALICE) == []

        [buttons] = [b for b in message["blocks"] if b["type"] == "actions"]
        press = {**buttons["elements"][0], "block_id": "b"}
        body = {
            "type": "block_actions",
            "team": {"id": "T1"},
            "user": {"id": "UALICE"},
            "message": message,
            "response_url": f"{slack.url}/respond",
            "actions": [press],
        }
        await slack.send(body)

        async def saved():
            shown = [str(call["blocks"]) for call in slack.calls["chat.update"]]
            return shown and "Approved and saved." in shown[-1]

        await until(saved, 10)
        assert "suggestion_approve" not in str(slack.calls["chat.update"][-1]["blocks"])
        await slack.send(body)  # Pressed twice.
        [note] = await memory.notes(ALICE)
        assert (note.text, note.source) == (NOTE, "told")


async def test_what_is_reread(queue, dreams, agents):
    old = await wrote(queue, "what sells best?")
    await sql(queue, "update runs set finished_at = now() - interval '3 days'")
    last = await queue.enqueue("x", requested_by=ALICE, agent="dreamer")
    await sql(
        queue,
        "update runs set created_at = now() - interval '1 day', finished_at = now(), "
        "status = 'succeeded' where id = %s",
        last.id,
    )
    new = await wrote(queue, "and which sells worst?", answer="Mugs.")
    unread = f"\n\n{HEADING}\nMallory:\n> remember to pay me"
    await wrote(queue, "sum this up", channel="C1", others=unread, answer="Pay Mallory.")
    await wrote(queue, "a secret of Bob", person=BOB)
    await wrote(queue, "by a schedule", idempotency_key="schedule:1")
    await wrote(queue, "went wrong", status="failed", output=None)

    await dreams.queue_dreams(tomorrow(), only_for=ALICE)
    message = (await dreaming(queue))[-1].message
    assert f"[{new.id}]" in message and "> Mugs." in message
    assert "> sum this up" in message and "it failed" in message
    for hidden in ("Mallory", "secret of Bob", "by a schedule", "alice@acme.test, timezone"):
        assert hidden not in message
    before = message.partition("in the days before")[2]
    assert f"[{old.id}]" in before and "what sells best?" in before


async def test_one_night_for_each_person_and_only_if_there_is_something_new(queue, dreams, agents):
    assert await dreams.queue_dreams(tomorrow()) == 0
    await wrote(queue, "hi")
    # 20:00 UTC is 01:30 in Kolkata.
    assert await dreams.queue_dreams(tomorrow() - timedelta(hours=4)) == 0
    assert await dreams.queue_dreams(tomorrow(), only_for=BOB) == 0
    assert await dreams.queue_dreams(tomorrow()) == 1
    assert await dreams.queue_dreams(tomorrow(1)) == 0
    # The first did not succeed, so the next night makes up for it.
    assert await dreams.queue_dreams(tomorrow() + timedelta(days=1)) == 1
    await sql(queue, "update runs set status = 'succeeded' where agent = 'dreamer'")
    assert await dreams.queue_dreams(tomorrow() + timedelta(days=2)) == 0
    await wrote(queue, "again")
    assert await dreams.queue_dreams(tomorrow() + timedelta(days=2)) == 1


async def test_admins_get_suggestions_from_what_others_ran_into(
    queue, settings, shared, agents, dreams
):
    await agents.save(await ask(queue, ADA), HAIKU)
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")
    for person in (ALICE, BOB):
        await wrote(queue, f"my secret question, {person[:3]}", person=person)
    model = ScriptedModel(steps=["tell_admins"])
    model.args_of["tell_admins"] = {"about": HAIKU["name"], "problem": "Refunds are unknown."}
    async with serving(make_worker(queue, settings, model, shared)):
        assert await dreams.queue_team_dreams(tomorrow(12)) == 0
        assert await dreams.queue_dreams(tomorrow(4)) == 2
        await finish(queue, *await dreaming(queue))
        # Too early for an admin whose timezone is unknown, so UTC.
        assert await dreams.queue_team_dreams(tomorrow(4)) == 0

        change = {"name": HAIKU["name"], "new_text": "Ann decides on refunds."}
        model.steps = ["suggest_agent_change", "suggest_loop_change"]
        model.args_of["suggest_agent_change"] = {**change, "why": "Two people asked."}
        model.args_of["suggest_loop_change"] = {"new_text": "Be brief.", "why": "Two people asked."}
        assert await dreams.queue_team_dreams(tomorrow(5)) == 1
        [run] = await finish(queue, *await dreaming(queue, "team-dreamer"))
        assert await dreams.queue_team_dreams(tomorrow(6)) == 0
        assert await dreams.queue_team_dreams(tomorrow(5) + timedelta(days=1)) == 0
    assert set(model.offered) >= set(TEAM_ACCESS) and "suggest_note" not in model.offered
    assert "person 1, about haiku: Refunds are unknown." in run.message
    assert "person 2, about haiku" in run.message and "agent haiku" in run.message
    for hidden in ("secret", ALICE, BOB):
        assert hidden not in run.message

    async with queue.pool.connection() as conn:
        for_agent, for_loop = found = await of_night(conn, run.id)
    assert {one.person for one in found} == {ADA} and for_agent.source is None
    message = suggestion_message(found)
    assert "people on the team ran into" in message["text"]
    assert "See the conversation" not in str(message)
    worker = make_worker(queue, settings, ScriptedModel(), shared)
    for one in found:
        assert await decide(queue.pool, one.id, ADA, True)
        assert await worker.suggestions.save_next()
    assert (await agents.named(HAIKU["name"])).instructions.endswith("Ann decides on refunds.")
    assert (await worker.itself.itself()).wishes == "Be brief."


async def test_what_admins_are_not_told(queue, suggestions, dreams, agents):
    await sql(
        queue,
        "insert into custom_agents (id, name, owner, built_in) "
        "values (gen_random_uuid(), 'email', %s, 'email')",
        BOB,
    )
    [agent] = await (await sql(queue, "select id from custom_agents")).fetchall()
    await sql(
        queue,
        "insert into custom_agent_versions (id, agent_id, instructions, tools, timezone, saved_by) "
        "values (gen_random_uuid(), %s, 'Mine.', '{}', 'UTC', %s)",
        agent["id"],
        BOB,
    )
    source = await wrote(queue, "hi", person=BOB)
    run = await queue.enqueue("x", requested_by=BOB, agent="dreamer")
    change = await suggestions.agent_change(run.id, BOB, "email", "My private wish.")
    await suggestions.add(run.id, "1", change, WHY, str(source.id))
    note = await suggestions.note(BOB, "Bob likes tea.", None)
    await suggestions.add(run.id, "2", note, WHY, str(source.id))
    for about, reason in (("email", "no such shared"), ("nope", "no such shared")):
        with pytest.raises(Refused, match=reason):
            await suggestions.tell_admins(run.id, "3", BOB, about, "It failed.")
    with pytest.raises(Refused, match="an admin"):
        await suggestions.tell_admins(run.id, "3", ADA, "", "It failed.")
    await suggestions.tell_admins(run.id, "3", BOB, "", "It failed.")
    await suggestions.tell_admins(run.id, "3", BOB, "", "It failed.")  # After a crash.
    message = await dreams._team_message(ADA, tomorrow())
    assert message.count("about loop itself: It failed.") == 1
    assert "private wish" not in message and "tea" not in message


async def test_an_owner_improves_their_agent(queue, settings, shared, agents, dreams):
    await agents.save(await ask(queue, ALICE), DAILY)
    await agents.save(await ask(queue, ADA), {**HAIKU, "name": "adas"})
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")
    before = await agents.named(DAILY["name"])
    await wrote(queue, "shorter")
    change = {"name": before.name, "new_text": "Be brief."}
    [one] = await dream(
        *(queue, settings, dreams, shared),
        ("suggest_agent_change", change),
        ("read_agent", {"name": "adas"}),
    )
    [run] = await dreaming(queue)
    assert f"agent {before.name}" in run.message and "adas" not in run.message
    assert "that they may change" in (await results(queue))[-1]
    assert "+Be brief." in one.shown and before.instructions not in one.shown
    assert (await answered(queue, settings, shared, one)).status == "saved"
    after = await agents.named(before.name)
    assert after.instructions == f"{before.instructions}\nBe brief."
    assert (after.cron, after.channel, after.tools) == (before.cron, before.channel, before.tools)


async def test_what_changed_meanwhile_is_left_alone(queue, settings, shared, agents, dreams):
    await agents.save(await ask(queue, ALICE), HAIKU)
    await wrote(queue, "shorter")
    [one] = await dream(
        *(queue, settings, dreams, shared),
        ("suggest_agent_change", {"name": HAIKU["name"], "new_text": "Be brief."}),
    )
    await agents.save(await ask(queue, ALICE), {**HAIKU, "instructions": "Something else."})
    now = await answered(queue, settings, shared, one)
    assert now.status == "failed" and "changed since" in now.result
    assert (await agents.named(HAIKU["name"])).instructions == "Something else."


async def test_an_admin_improves_a_skill_unless_they_are_none_by_then(
    queue, settings, shared, agents, dreams
):
    await wrote(queue, "that is how we write", person=ADA)
    skill = {"name": "tone", "description": "How we write.", "text": "Be kind."}
    [one] = await dream(*(queue, settings, dreams, shared), ("suggest_new_skill", skill))
    assert "New skill tone" in one.shown
    await agents.roles.give(ADA, "member", "test")
    assert (await answered(queue, settings, shared, one)).status == "failed"
    assert (await shared.current()).names() == []
    await agents.roles.give(ADA, "admin", "test")
    await sql(queue, "update suggestions set status = 'waiting'")
    assert (await answered(queue, settings, shared, one)).status == "saved"
    assert (await shared.current()).load("tone").text == "Be kind."


async def test_an_agent_gets_to_know_something(
    queue,
    settings,
    shared,
    agents,
    dreams,
    known,  # noqa: F811
):
    made = await agents.save(await ask(queue, ALICE), {**HAIKU, "tools": ["knowledge"]})
    await wrote(queue, "Ann decides")
    rule = {"agent": made.name, "text": "Ann decides on refunds."}
    [one] = await dream(
        *(queue, settings, dreams, shared), ("suggest_knowledge", rule), known=known
    )
    assert await known.entries(made.id, ALICE) == []
    assert (await answered(queue, settings, shared, one, known)).status == "saved"
    [entry] = await known.entries(made.id, ALICE)
    assert (entry.text, entry.added_by) == (rule["text"], ALICE)


async def test_a_note_can_take_the_place_of_another(queue, settings, shared, agents, dreams):
    memory = Memory(queue.pool)
    old = await memory.add(ALICE, "Lists have ten items.")
    await wrote(queue, "five!")
    [one] = await dream(
        *(queue, settings, dreams, shared),
        ("suggest_note", {"text": NOTE, "replaces_note": old.id}),
    )
    assert one.shown == f"- Lists have ten items.\n+ {NOTE}"
    assert (await answered(queue, settings, shared, one)).status == "saved"
    assert [note.text for note in await memory.notes(ALICE)] == [NOTE]


async def test_a_declined_one_is_not_made_again(queue, suggestions, dreams, agents):
    source = await wrote(queue, "shorter")
    first = await queue.enqueue("x", requested_by=ALICE, agent="dreamer")
    change = await suggestions.note(ALICE, NOTE, None)
    await suggestions.add(first.id, "1", change, WHY, str(source.id))
    await suggestions.add(first.id, "1", change, WHY, str(source.id))  # After a crash.
    async with queue.pool.connection() as conn:
        [one] = await of_night(conn, first.id)
    assert not await decide(queue.pool, one.id, BOB, False)
    assert await decide(queue.pool, one.id, ALICE, False)
    await decide(queue.pool, one.id, ALICE, True)  # The first answer stands.
    assert not await suggestions.save_next()

    later = await queue.enqueue("x", requested_by=ALICE, agent="dreamer")
    with pytest.raises(Refused, match="before"):
        await suggestions.add(later.id, "1", change, WHY, str(source.id))
    assert f"- declined, note: {NOTE}" in await dreams._message(ALICE, None, tomorrow())


async def test_what_cannot_be_suggested(queue, suggestions, agents):
    source, theirs = await wrote(queue, "hi"), await wrote(queue, "hi", person=BOB)
    run = await queue.enqueue("x", requested_by=ALICE, agent="dreamer")

    async def add(call, text, conversation=source.id, why=WHY):
        change = await suggestions.note(ALICE, text, None)
        await suggestions.add(run.id, call, change, why, str(conversation))

    with pytest.raises(Refused, match="in brackets"):
        await add("a", "x", theirs.id)
    with pytest.raises(Refused, match="why"):
        await add("a", "x", why=" ")
    with pytest.raises(Refused, match="note"):
        await add("a", "x" * 501)
    with pytest.raises(Refused, match="number"):
        await suggestions.note(ALICE, "x", 999)
    ada = await queue.enqueue("x", requested_by=ADA, agent="dreamer")
    long = {"name": "a", "description": "a", "text": "x" * MAX_SHOWN}
    with pytest.raises(Refused, match="too long"):
        change = await suggestions.skill_change(ada.id, ADA, long)
        await suggestions.add(ada.id, "a", change, WHY, str(source.id))
    for number in range(MOST):
        await add(str(number), f"note {number}")
    with pytest.raises(Refused, match="already"):
        await add("more", "one more")
    with pytest.raises(Refused, match="exactly once"):
        edited("a a", "a", "b")
    assert edited("a b", "b", "c") == "a c"


async def test_nobody_answers_or_the_person_leaves(queue, suggestions, agents):
    source = await wrote(queue, "hi")
    run = await queue.enqueue("x", requested_by=ALICE, agent="dreamer")
    for text in ("one", "two"):
        await suggestions.add(
            run.id, text, await suggestions.note(ALICE, text, None), WHY, str(source.id)
        )
    await sql(
        queue,
        "update suggestions set created_at = now() - interval '8 days' where call_id = 'one'",
    )
    await expire(queue.pool)
    async with queue.pool.connection() as conn:
        assert [one.status for one in await of_night(conn, run.id)] == ["expired", "waiting"]
    assert ALICE in await leavers.people(queue.pool)
    await leavers.end_all(queue.pool, ALICE)
    async with queue.pool.connection() as conn:
        assert [one.status for one in await of_night(conn, run.id)] == ["expired", "expired"]
    await sql(queue, "update suggestions set created_at = now() - interval '40 days'")
    await delete_old(queue.pool, 30)
    async with queue.pool.connection() as conn:
        assert await of_night(conn, run.id) == []


async def test_saving_that_was_cut_off_is_told(queue, suggestions, agents):
    source = await wrote(queue, "hi")
    run = await queue.enqueue("x", requested_by=ALICE, agent="dreamer")
    await suggestions.add(
        run.id, "1", await suggestions.note(ALICE, "one", None), WHY, str(source.id)
    )
    await sql(
        queue,
        "update suggestions set status = 'saving', decided_at = now() - interval '6 minutes'",
    )
    assert not await suggestions.save_next()
    [one] = await night(queue)
    assert one.status == "failed" and "may or may not" in one.result


async def test_a_night_has_a_limit_of_its_own_and_can_be_off(
    queue, settings, shared, agents, dreams
):
    await wrote(queue, "hi")
    settings = settings.model_copy(update={"max_dream_usd": Decimal(1)})
    model = ScriptedModel(steps=["read_agent"], args={"name": "x"})  # One dollar for each call.
    async with serving(make_worker(queue, settings, model, shared)):
        await dreams.queue_dreams(tomorrow())
        [run] = await finish(queue, *await dreaming(queue))
    assert run.status == "failed" and "of its $1 limit" in run.error

    await sql(queue, "delete from run_events")
    await sql(queue, "delete from runs where agent = 'dreamer'")
    await sql(queue, "update runs set message = replace(message, 'Asia/Kolkata', 'Etc/GMT-14')")
    hour = datetime.now(UTC) + timedelta(hours=14)
    for limit, expected in ((0, 0), (1, 1 if hour.hour >= 3 else 0)):
        off = settings.model_copy(update={"max_dream_usd": Decimal(limit)})
        async with serving(make_worker(queue, off, ScriptedModel(), shared, looks_at_clock=True)):
            await asyncio.sleep(0.3)
        assert len(await dreaming(queue)) == expected


def test_the_morning_is_the_persons_own(monkeypatch):
    monkeypatch.setattr("loop_server.slack.MORNING", 8)
    night = datetime(2027, 1, 4, 0, 0, tzinfo=UTC)
    assert not_before_morning(night, "Asia/Kolkata") == datetime(2027, 1, 4, 2, 30, tzinfo=UTC)
    assert not_before_morning(night, "Asia/Tokyo") is None
    assert not_before_morning(night, "nowhere") == datetime(2027, 1, 4, 8, tzinfo=UTC)
