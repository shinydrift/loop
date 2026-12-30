"""Limits on what agents cost, how long they take and the like, on the health page."""

from datetime import UTC, datetime, timedelta

import pytest
from test_agent_pages import ADMIN, ANN, BOB, CAROL, agents, enter, make  # noqa: F401
from test_custom import for_email, sql
from test_goals import answered
from test_health import ran, took
from test_knowledge import known  # noqa: F401

from loop_server.admin import Admin
from loop_server.custom import Refused
from loop_server.dreams import Dreams
from loop_server.health_limits import Limits, _shown
from loop_server.memory import TEAM_DREAMER
from loop_server.skills import Skills
from loop_server.standing import since
from loop_server.suggestions import Suggestions


@pytest.fixture
def limits(queue):
    return Limits(queue.pool)


async def test_what_is_counted(queue, agents, limits):  # noqa: F811
    sales = await make(queue, agents)
    for seconds in (2, 4, 30):
        await ran(queue, *took(seconds, cost=0.5), agent=sales.key)
    await ran(queue, *took(5, "failed"), agent=sales.key, status="failed", error="no")
    await ran(queue, *took(5, "failed"), agent=sales.key, status="failed", ago=timedelta(days=8))
    for measure, target in (("failed", "10%"), ("time", "20"), ("cost", "$1,5"), ("runs", "4")):
        await limits.put(ANN, "sales", measure, target)
    await limits.put(ADMIN, "loop", "time", "5")
    found = await limits.look(ANN)
    assert [(one.title, one.now, one.target, one.state) for one in found] == [
        ("At most 10% of runs fail", "25%", "10%", "Missed"),
        ("A run typically takes at most 20 s", "4.5 s", "20 s", "Met"),
        ("Costs at most $1.5 in 7 days", "$1.50", "$1.50", "Met"),
        ("At least 4 runs in 7 days", "4", "4", "Met"),
    ]
    assert found[0].note == "1 of 4 runs failed in 7 days"
    assert len(await limits.look(ADMIN)) == 5
    assert await limits.look(BOB) == await limits.look(CAROL) == []


async def test_drafts_that_were_sent(queue, agents, limits):  # noqa: F811
    email = await for_email(queue, ANN, "sales")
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
    await limits.put(ANN, "sales", "drafts", "70")
    [one] = await limits.look(ANN)
    assert (one.now, one.state, one.note) == ("50%", "Missed", "1 of 2 sent drafts")
    # What someone has their email agent do is not for admins.
    assert await limits.look(ADMIN) == []
    with pytest.raises(Refused, match="Only agents for email"):
        await limits.put(ADMIN, "loop", "drafts", "70")


async def test_who_may_set_them_and_what_they_can_be(queue, agents, limits):  # noqa: F811
    await make(queue, agents)
    for person, name in ((BOB, "sales"), (CAROL, "sales"), (ANN, "loop"), (ANN, "nobody")):
        with pytest.raises(Refused, match="no agent"):
            await limits.put(person, name, "runs", "1")
    for measure, target in (
        ("other", "1"),
        ("failed", "101"),
        ("failed", "NaN"),
        ("failed", "-1"),
        ("time", "soon"),
    ):
        with pytest.raises(Refused):
            await limits.put(ANN, "sales", measure, target)
    await limits.put(ADMIN, "sales", "runs", "1")
    # A new one takes the place of the old.
    await limits.put(ANN, "sales", "runs", "2")
    [one] = await limits.look(ANN)
    assert one.target == "2"
    with pytest.raises(Refused):
        await limits.remove(BOB, one.id)
    await limits.remove(ANN, one.id)
    assert await limits.look(ADMIN) == []


async def test_a_limit_that_is_passed_leads_to_suggestions(queue, agents, limits, tmp_path):  # noqa: F811
    dreams = Dreams(Suggestions(queue.pool, Admin(queue.pool, Skills(tmp_path, queue.pool))))
    night = (datetime.now(UTC) + timedelta(days=1)).replace(hour=6)
    sales = await make(queue, agents)
    await answered(queue, sales)
    await limits.put(ANN, "sales", "runs", "1")
    assert await dreams.queue_team_dreams(night) == 0
    await limits.put(ANN, "sales", "cost", "0.1")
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
    [_, missed] = sorted(await limits.look(ADMIN), key=lambda one: one.state == "Missed")
    assert since(missed, None, night) and not since(missed, night, night)


async def test_answers_that_have_to_be_there_by_a_time(queue, agents, limits, enter):  # noqa: F811
    sales = await make(queue, agents, cron="0 9 * * *", timezone="Asia/Kolkata")
    await make(queue, agents, name="other")
    with pytest.raises(Refused, match="on a schedule"):
        await limits.put(ANN, "other", "by", "09:15")
    for wrong in ("24:00", "9", "nine", "09:60", ""):
        with pytest.raises(Refused, match="time of day"):
            await limits.put(ANN, "sales", "by", wrong)
    await limits.put(ANN, "sales", "by", "9:15")
    [one] = await limits.look(ANN)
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
    [one] = await limits.look(ANN)
    assert (one.now, one.state) == ("09:10", "Met")
    await posted(3, 50)
    [one] = await limits.look(ANN)
    assert (one.now, one.state, one.target) == ("09:20", "Missed", "09:15")
    assert "2 answers in 7 days" in one.note
    await posted(20, 0)
    assert (await limits.look(ANN))[0].now == "01:30 the next day"
    assert _shown("by", 2 * 1_440 + 61) == "01:01, 2 days later"
    await posted(3, 31, status="failed")
    [one] = await limits.look(ANN)
    assert (one.now, one.state) == ("No answer", "Missed")
    assert one.note == "1 of 4 answers never came"
    ann = await enter(ANN)
    assert "Its answer is there by 09:15" in await ann.get("/health")


async def test_on_the_health_page(queue, agents, enter):  # noqa: F811
    await make(queue, agents)
    ann = await enter(ANN)
    await ann.get("/health?days=1&agent=sales")
    assert ann.data["limits"] == [] and ann.data["limited"] == ["sales"]
    await ann.send("/health?days=1&agent=sales", measure="runs", target="5", **{"for": "sales"})
    assert ann.page.headers["location"] == "/health?days=1&agent=sales"
    shown = await ann.get("/health")
    assert "Past its limit" in shown and ann.data["limits"][0]["state"] == "Missed"
    await ann.get("/health?agent=other")
    assert ann.data["limits"] == ann.data["alerts"] == []
    await ann.send("/health", measure="failed", target="many", **{"for": "sales"})
    assert ann.page.status_code == 400
    await ann.get("/health")
    id = ann.data["limits"][0]["id"]
    bob = await enter(BOB)
    await bob.get("/health")
    assert bob.data["limits"] == bob.data["limited"] == []
    for wrong in (id, "x"):
        await bob.send("/health", remove=wrong)
        assert bob.page.status_code == 400
        await bob.get("/health")
    await ann.send("/health", remove=id)
    await ann.get("/health")
    assert ann.data["limits"] == []
