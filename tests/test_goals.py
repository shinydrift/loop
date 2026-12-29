"""Goals for agents: who sets them, what is counted, and what a model reads and says."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from scripted import ScriptedModel
from test_agent_pages import ADMIN, ANN, BOB, CAROL, agents, enter, make  # noqa: F401
from test_custom import sql
from test_health import ran, took
from test_knowledge import known  # noqa: F401
from test_worker import finish, serving

from loop_server.admin import Admin
from loop_server.agents import CustomBuilder, build_agents
from loop_server.custom import Refused
from loop_server.dreams import Dreams
from loop_server.goals import PURPOSE, Goals, _shown, in_words, since
from loop_server.memory import GOAL_CHECKER, TEAM_DREAMER
from loop_server.retention import delete_old
from loop_server.skills import Skills
from loop_server.suggestions import Suggestions
from loop_server.worker import Worker

NUMBER = "Gives the order number"


@pytest.fixture
def goals(queue):
    return Goals(queue.pool)


async def answered(queue, agent, message="Is it late?", output="Yes.", person=CAROL, **options):
    run = await ran(queue, *took(4, cost=0.5), agent=agent.key, requested_by=person, **options)
    await sql(
        queue, "update runs set message = %s, output = %s where id = %s", message, output, run.id
    )
    return run


async def check(queue, settings, goals, verdicts, **options):
    """One reading, in which the model says this."""
    limits = {"max_goal_usd": 50, "max_day_usd": 500, "max_person_day_usd": 500}
    settings = settings.model_copy(update={name: Decimal(usd) for name, usd in limits.items()})
    model = ScriptedModel(steps=["record_verdicts"])
    model.args_of["record_verdicts"] = {"verdicts": verdicts}
    built = build_agents(model, queue)
    worker = Worker(queue, built["assistant"], settings, built, CustomBuilder(model, queue).build)
    async with serving(worker):
        await goals.queue_checks(**options)
        cur = await sql(
            queue, "select id from runs where agent = %s order by seq desc limit 1", GOAL_CHECKER
        )
        [run] = await finish(queue, await queue.get((await cur.fetchone())["id"]))
    assert run.status == "succeeded", run.error
    return run


async def test_what_is_counted(queue, agents, goals):  # noqa: F811
    sales = await make(queue, agents)
    for seconds in (2, 4, 30):
        await ran(queue, *took(seconds, cost=0.5), agent=sales.key)
    await ran(queue, *took(5, "failed"), agent=sales.key, status="failed", error="no")
    await ran(queue, *took(5, "failed"), agent=sales.key, status="failed", ago=timedelta(days=8))
    for measure, target in (("failed", "10%"), ("time", "20"), ("cost", "$1,5"), ("runs", "4")):
        await goals.add(ANN, "sales", measure, target)
    await goals.add(ADMIN, "loop", "time", "5")
    found = {one.goal.measure: one for one in await goals.look(ANN)}
    shown = {name: (one.shown, one.target, one.state) for name, one in found.items()}
    assert shown == {
        "failed": ("25%", "10%", "Missed"),
        "time": ("4.5 s", "20 s", "Met"),
        "cost": ("$1.50", "$1.50", "Met"),
        "runs": ("4", "4", "Met"),
    }
    assert found["failed"].title == "At most 10% of runs fail"
    assert found["failed"].note == "1 of 4 runs failed in 7 days"
    assert len(await goals.look(ADMIN)) == 5
    assert await goals.look(BOB) == await goals.look(CAROL) == []


async def test_drafts_that_were_sent(queue, agents, goals):  # noqa: F811
    email = await make(queue, agents)
    await sql(queue, "update custom_agents set built_in = 'email' where id = %s", email.id)
    await sql(queue, "insert into mailboxes (address, bookmark) values ('ann@acme.test', '1')")
    for i, match in enumerate((0.95, 0.3, None)):
        run = await answered(queue, email)
        await sql(
            queue,
            "insert into emails (id, mailbox, message_id, conversation, sender, subject, "
            "received_at, run_id, draft, sent_match) "
            "values (gen_random_uuid(), 'ann@acme.test', %s, 'c', 's', 's', now(), %s, 'd', %s)",
            *(str(i), run.id, match),
        )
    await goals.add(ANN, "sales", "drafts", "70")
    [one] = await goals.look(ANN)
    assert (one.now, one.state, one.note) == (50, "Missed", "1 of 2 sent drafts")
    # What someone has their email agent do is not for admins.
    assert await goals.look(ADMIN) == []
    with pytest.raises(Refused, match="Only agents for email"):
        await goals.add(ADMIN, "loop", "drafts", "70")


async def test_who_may_set_them_and_what_they_can_be(queue, agents, goals):  # noqa: F811
    await make(queue, agents)
    for person, name in ((BOB, "sales"), (CAROL, "sales"), (ANN, "loop"), (ANN, "nobody")):
        with pytest.raises(Refused, match="no agent"):
            await goals.add(person, name, "runs", "1")
    for measure, target, text in (
        ("other", "1", ""),
        ("failed", "101", ""),
        ("failed", "NaN", ""),
        ("failed", "-1", ""),
        ("time", "soon", ""),
        ("read", "90", " "),
        ("read", "90", "x" * 301),
    ):
        with pytest.raises(Refused):
            await goals.add(ANN, "sales", measure, target, text)
    await goals.add(ADMIN, "sales", "runs", "1")
    with pytest.raises(Refused, match="already"):
        await goals.add(ANN, "sales", "runs", "2")
    [one] = await goals.look(ANN)
    with pytest.raises(Refused):
        await goals.remove(BOB, one.goal.id)
    await goals.remove(ANN, one.goal.id)
    assert await goals.look(ADMIN) == []
    for i in range(10):
        await goals.add(ANN, "sales", "read", "90", f"Goal {i}")
    with pytest.raises(Refused, match="at most 10"):
        await goals.add(ANN, "sales", "runs", "1")


async def test_a_model_reads_answers(queue, settings, agents, goals, monkeypatch):  # noqa: F811
    monkeypatch.setattr("loop_server.goals.MAX_ALL", 10_000)
    sales = await make(queue, agents)
    runs = [await answered(queue, sales, output=f"Answer {i}\n> x") for i in range(4)]
    await answered(queue, sales, message="Old one", ago=timedelta(days=9))
    await answered(queue, sales, message="Failed one", status="failed")
    # Text that others wrote is read too, but what is said about it goes no further.
    await sql(queue, "update runs set outside_text = true where id = %s", runs[0].id)
    await goals.add(ANN, "sales", "read", "90", NUMBER)
    await goals.add(ANN, "sales", "read", "50", "Is polite")
    assert {one.note for one in await goals.look(ANN)} == {"Not read yet"}

    verdicts = [
        {"goal": 1, "conversation": n, "met": n > 2, "reason": f"Reason {n}."} for n in (1, 2, 3)
    ]
    verdicts += [{"goal": 2, "conversation": n, "met": True} for n in (1, 2, 3, 4)]
    verdicts += [{"goal": 7, "conversation": 1, "met": True}]
    run = await check(queue, settings, goals, verdicts)
    assert run.requested_by == ANN and run.purpose == PURPOSE
    assert f"1. {NUMBER}\n2. Is polite" in run.message and "> Answer 1\n> > x" in run.message
    assert "Conversation 4" in run.message and "Old one" not in run.message
    assert "Failed one" not in run.message
    # It heard which one it left out.
    cur = await sql(
        queue, "select detail->>'result' as r from run_events where kind = 'tool_finished'"
    )
    assert "missing: goal 1, conversation 4" in (await cur.fetchone())["r"]

    seen = await goals.look(ADMIN)
    missed, met = seen[0], seen[-1]
    assert (missed.title, missed.shown, missed.state) == (NUMBER, "33.3%", "Missed")
    assert missed.note == "1 of 3 answers, 1 more did not apply" and met.shown == "100%"
    assert {miss.reason for miss in missed.misses} == {"Reason 1.", "Reason 2."}
    # Whoever may not read what others wrote gets the numbers only.
    theirs = (await goals.look(ANN))[0]
    assert theirs.shown == "33.3%" and theirs.misses == ()
    outside = {miss.reason for miss in missed.misses if miss.outside_text}
    words = in_words([missed])
    assert all((reason in words) != (reason in outside) for reason in ("Reason 1.", "Reason 2."))

    # Once a week.
    assert await goals.queue_checks() == 0
    later = datetime.now(UTC) + timedelta(days=6.9)
    assert await goals.queue_checks(now=later) == 0
    await answered(queue, sales)
    assert await goals.queue_checks(now=datetime.now(UTC) + timedelta(days=7.1), only_for=BOB) == 0
    await sql(
        queue, "update runs set finished_at = now() + interval '7 days' where agent = %s", sales.key
    )
    assert await goals.queue_checks(now=datetime.now(UTC) + timedelta(days=7.1)) == 1

    await sql(queue, "update runs set finished_at = now() - interval '40 days'")
    await delete_old(queue.pool, 30)
    cur = await sql(queue, "select count(*) as n from goal_checks where reason <> ''")
    assert (await cur.fetchone())["n"] == 0


async def test_no_reading_for_whoever_lost_the_role(queue, agents, goals):  # noqa: F811
    sales = await make(queue, agents)
    await answered(queue, sales)
    await goals.add(ANN, "sales", "read", "90", NUMBER)
    await sql(queue, "delete from roles where person = %s", ANN)
    assert await goals.queue_checks() == 0
    await sql(queue, "insert into roles (person, role, given_by) values (%s, 'builder', 'x')", ANN)
    assert await goals.queue_checks() == 1
    assert await goals.queue_checks() == 0


async def test_a_missed_goal_leads_to_suggestions(queue, agents, goals, tmp_path):  # noqa: F811
    dreams = Dreams(Suggestions(queue.pool, Admin(queue.pool, Skills(tmp_path, queue.pool))))
    night = (datetime.now(UTC) + timedelta(days=1)).replace(hour=6)
    sales = await make(queue, agents)
    await answered(queue, sales)
    await goals.add(ANN, "sales", "runs", "1")
    assert await dreams.queue_team_dreams(night) == 0
    await goals.add(ANN, "sales", "cost", "0.1")
    assert await dreams.queue_team_dreams(night) == 1
    cur = await sql(queue, "select id, message from runs where agent = %s", TEAM_DREAMER)
    run = await cur.fetchone()
    assert "sales: Costs at most $0.1 in 7 days (target $0.10, now $0.50" in run["message"]
    # Not again each night.
    await sql(
        queue,
        "update runs set status = 'succeeded', finished_at = now(), created_at = %s where id = %s",
        *(night, run["id"]),
    )
    assert await dreams.queue_team_dreams(night + timedelta(days=1)) == 0
    assert await dreams.queue_team_dreams(night + timedelta(days=8)) == 1
    [_, missed] = sorted(await goals.look(ADMIN), key=lambda one: one.state == "Missed")
    assert since(missed, None, night) and not since(missed, night, night)


async def test_the_page(queue, agents, goals, enter):  # noqa: F811
    await make(queue, agents)
    ann = await enter(ANN)
    await ann.get("/goals")
    assert ann.data["goals"] == [] and ann.data["agents"]
    form = {"agent": "sales", "measure": "read", "target": "95", "text": "Names <b>it</b>"}
    await ann.send("/goals", **form)
    assert ann.page.status_code == 303
    await ann.get("/goals")
    [shown] = ann.data["goals"]
    assert "Names <b>it" in shown["title"] and "Not read yet" in shown["note"]
    assert "<b>it" not in ann.page.text
    shown = await ann.send("/goals", **form)
    assert ann.page.status_code == 400 and "such a goal already" in shown
    await ann.send("/goals", agent="sales", measure="runs", target="5")
    assert "Goal missed" in await ann.get("/health")
    assert "At least 5 runs" not in await ann.get("/health?agent=other")
    await ann.get("/goals")
    await ann.send("/goals", remove=ann.data["goals"][0]["id"])
    assert len(await goals.look(ANN)) == 1
    await ann.get("/goals")
    await ann.send("/goals", remove="x")
    assert ann.page.status_code == 400
    assert (await ann.client.post("/goals", data={**form, "key": "x"})).status_code == 403

    carol = await enter(CAROL)
    await carol.get("/goals")
    assert carol.data["agents"] == [] and carol.data["goals"] == []
    bob = await enter(BOB)
    await bob.get("/goals")
    assert bob.data["agents"] == [] and bob.data["goals"] == []


async def test_the_cost_of_a_reading_is_capped(queue, settings, agents, goals):  # noqa: F811
    sales = await make(queue, agents)
    await answered(queue, sales)
    await goals.add(ANN, "sales", "read", "90", NUMBER)
    off = settings.model_copy(update={"max_goal_usd": Decimal(0)})
    built = build_agents(ScriptedModel(), queue)
    await Worker(queue, built["assistant"], off, built).start_due()
    cur = await sql(queue, "select count(*) as n from runs where agent = %s", GOAL_CHECKER)
    assert (await cur.fetchone())["n"] == 0


async def test_answers_that_have_to_be_there_by_a_time(queue, agents, goals, enter):  # noqa: F811
    sales = await make(queue, agents, cron="0 9 * * *", timezone="Asia/Kolkata")
    await make(queue, agents, name="other")
    with pytest.raises(Refused, match="on a schedule"):
        await goals.add(ANN, "other", "by", "09:15")
    for wrong in ("24:00", "9", "nine", "09:60", ""):
        with pytest.raises(Refused, match="time of day"):
            await goals.add(ANN, "sales", "by", wrong)
    await goals.add(ANN, "sales", "by", "9:15")
    [one] = await goals.look(ANN)
    assert (one.title, one.state) == ("Its answer is there by 09:15", "No data yet")

    day = (datetime.now(UTC) - timedelta(days=2)).replace(second=0, microsecond=0)

    async def posted(hour, minute, status="succeeded", later=0, **options):
        """Began at 09:00 in Kolkata, which is 03:30 here."""
        run = await answered(queue, sales, status=status)
        began = day.replace(hour=3, minute=30)
        done = day.replace(hour=hour, minute=minute) + timedelta(days=later)
        await sql(
            queue,
            "update runs set created_at = %s, finished_at = %s, delivered_at = %s, "
            "post_to = 'C1' where id = %s",
            *(began, done, done, run.id),
        )

    # What people ask it themselves has no time to be there by.
    await answered(queue, sales)
    await posted(3, 40)
    [one] = await goals.look(ANN)
    assert (one.shown, one.state) == ("09:10", "Met")
    await posted(3, 50)
    [one] = await goals.look(ANN)
    assert (one.shown, one.state, one.target) == ("09:20", "Missed", "09:15")
    assert "2 answers in 7 days" in one.note
    await posted(20, 0)
    assert (await goals.look(ANN))[0].shown == "01:30 the next day"
    assert _shown("by", 2 * 1_440 + 61) == "01:01, 2 days later"
    await posted(3, 31, status="failed")
    [one] = await goals.look(ANN)
    assert (one.shown, one.state) == ("No answer", "Missed")
    assert one.note == "1 of 4 answers never came"
    ann = await enter(ANN)
    assert "Its answer is there by 09:15" in await ann.get("/goals")
