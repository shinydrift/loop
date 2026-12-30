"""Goals: who sets them, which agents have them, and what a model reads and says."""

from argparse import Namespace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from scripted import ScriptedModel
from test_agent_pages import ADMIN, ANN, BOB, CAROL, agents, enter, make  # noqa: F401
from test_custom import for_email, sql
from test_health import ran, took
from test_knowledge import known  # noqa: F401
from test_worker import finish, serving

from loop_server.agents import CustomBuilder, build_agents
from loop_server.cases import Cases
from loop_server.cli import _cases, add_goals
from loop_server.custom import Refused
from loop_server.evals import Case, load, load_goals
from loop_server.goals import MOST_GOALS, PURPOSE, Goals, _checked_text
from loop_server.memory import GOAL_CHECKER
from loop_server.retention import delete_old
from loop_server.scores import folder
from loop_server.standing import in_words
from loop_server.traces import ITSELF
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


def texts(shown):
    return {one.goal.text: [agent.name for agent in one.agents] for one in shown}


async def test_one_goal_for_several_agents(queue, agents, goals):  # noqa: F811
    sales, other = await make(queue, agents), await make(queue, agents, name="other")
    id = await goals.add(ANN, f"  {NUMBER}\n", ["sales"])
    # The same words are the same goal.
    assert await goals.add(ANN, NUMBER, ["other"]) == id
    assert texts(await goals.seen(ANN)) == {NUMBER: ["other", "sales"]}
    assert [one.id for one in await goals.of(sales.id)] == [id]
    assert await goals.of(None) == []
    await goals.give_to(ANN, id, ["sales"], ["sales", "other"])
    assert await goals.of(other.id) == []
    # What somebody else added since they opened the page stays.
    second = await goals.add(ADMIN, "Is polite", ["sales"])
    await goals.choose_for(ANN, sales.id, [], [id])
    assert [one.id for one in await goals.of(sales.id)] == [second]
    await goals.choose_for(ANN, sales.id, [id], [second])
    assert [one.id for one in await goals.of(sales.id)] == [id]
    await goals.change(ANN, id, "Names the order")
    assert [one.text for one in await goals.of(sales.id)] == ["Names the order"]
    await goals.remove(ANN, id)
    assert await goals.of(sales.id) == [] and texts(await goals.seen(ANN)) == {}


async def test_who_may_set_them(queue, agents, goals):  # noqa: F811
    sales = await make(queue, agents)
    for person, name in ((BOB, "sales"), (CAROL, "sales"), (ANN, "loop"), (ANN, "nobody")):
        with pytest.raises(Refused):
            await goals.add(person, NUMBER, [name])
    for text in (" ", "x" * 301):
        with pytest.raises(Refused, match="1 to 300"):
            await goals.add(ANN, text, ["sales"])
    id = await goals.add(ANN, NUMBER, ["sales"])
    # Another builder can use it for their own agent, but not change it for others.
    await make(queue, agents, BOB, name="his")
    [seen] = await goals.seen(BOB)
    assert (seen.agents, seen.others, seen.may_change) == ((), 1, False)
    await goals.give_to(BOB, id, ["his"], ["his"])
    for change in (goals.change(BOB, id, "x"), goals.remove(BOB, id)):
        with pytest.raises(Refused, match="may change"):
            await change
    with pytest.raises(Refused):
        await goals.choose_for(BOB, sales.id, [], [id])
    with pytest.raises(Refused):
        await goals.give_to(BOB, id, [], ["sales"])
    assert await goals.seen(CAROL) == [] and await goals.look(CAROL) == []
    [seen] = await goals.seen(ADMIN)
    assert seen.may_change and [one.name for one in seen.agents] == ["his", "sales"]
    for i in range(9):
        await goals.add(ANN, f"Goal {i}", ["sales"])
    with pytest.raises(Refused, match="at most 10"):
        await goals.add(ANN, "One more", ["sales"])
    assert "One more" not in texts(await goals.seen(ANN))


async def test_a_goal_of_an_email_agent_stays_private(queue, agents, goals):  # noqa: F811
    await for_email(queue, ANN, "inbox")
    await make(queue, agents, BOB, name="his")
    id = await goals.add(ANN, "Never mentions the merger", ["inbox"])
    assert await goals.seen(ADMIN) == await goals.seen(BOB) == [] == await goals.look(ADMIN)
    with pytest.raises(Refused, match="no such goal"):
        await goals.give_to(BOB, id, ["his"], ["his"])
    # Also once no agent has it any more.
    await goals.give_to(ANN, id, [], ["inbox"])
    assert await goals.seen(ADMIN) == [] and len(await goals.seen(ANN)) == 1


async def test_a_model_reads_answers(queue, settings, agents, goals, monkeypatch):  # noqa: F811
    monkeypatch.setattr("loop_server.goals.MAX_ALL", 10_000)
    sales = await make(queue, agents)
    runs = [await answered(queue, sales, output=f"Answer {i}\n> x") for i in range(4)]
    await answered(queue, sales, message="Old one", ago=timedelta(days=9))
    await answered(queue, sales, message="Failed one", status="failed")
    # Text that others wrote is read too, but what is said about it goes no further.
    await sql(queue, "update runs set outside_text = true where id = %s", runs[0].id)
    await goals.add(ANN, NUMBER, ["sales"])
    await goals.add(ANN, "Is polite", ["sales"])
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
    assert (missed.title, missed.now, missed.state) == (NUMBER, "33%", "Missed")
    assert missed.note == "1 of 3 answers, 1 more did not apply" and met.now == "100%"
    assert {miss.reason for miss in missed.misses} == {"Reason 1.", "Reason 2."}
    # Whoever may not read what others wrote gets the numbers only.
    theirs = (await goals.look(ANN))[0]
    assert theirs.now == "33%" and theirs.misses == ()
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


async def test_each_agent_is_read_by_itself(queue, agents, goals):  # noqa: F811
    sales, other = await make(queue, agents), await make(queue, agents, name="other")
    for agent in (sales, other):
        await answered(queue, agent)
    id = await goals.add(ANN, NUMBER, ["sales", "other"])
    assert await goals.queue_checks() == 2
    await sql(queue, "update runs set status = 'succeeded' where agent = %s", GOAL_CHECKER)
    await sql(queue, "update goal_checks set met = (agent_id = %s), reason = 'So it is.'", sales.id)
    found = {one.agent: one.state for one in await goals.look(ANN)}
    assert found == {"sales": "Met", "other": "Missed"}
    # New words were not read yet. They are once they had time to settle.
    await goals.change(ANN, id, "Names the order")
    assert {one.note for one in await goals.look(ANN)} == {"Not read yet"}
    assert await goals.queue_checks() == 0
    later = datetime.now(UTC) + timedelta(days=1)
    assert await goals.queue_checks(now=later) == 2


async def test_no_reading_for_whoever_lost_the_role(queue, agents, goals):  # noqa: F811
    sales = await make(queue, agents)
    await answered(queue, sales)
    await goals.add(ANN, NUMBER, ["sales"])
    await sql(queue, "delete from roles where person = %s", ANN)
    assert await goals.queue_checks() == 0
    await sql(queue, "insert into roles (person, role, given_by) values (%s, 'builder', 'x')", ANN)
    assert await goals.queue_checks() == 1
    assert await goals.queue_checks() == 0


async def test_the_pages(queue, agents, goals, enter):  # noqa: F811
    agent = await make(queue, agents)
    ann = await enter(ANN)
    await ann.get("/goals")
    assert ann.data["goals"] == [] and ann.data["agents"] == ["sales"]
    await ann.send("/goals", do="add", text="Names <b>it</b>", agent="sales")
    assert ann.page.headers["location"] == "/goals"
    await ann.get("/goals")
    [shown] = ann.data["goals"]
    assert shown["text"] == "Names <b>it</b>" and "<b>it" not in ann.page.text
    assert shown["standings"][0]["note"] == "Not read yet" and shown["may_change"]
    path, id = f"/goals/{shown['id']}", shown["id"]
    await ann.get(path)
    await ann.send("/goals", do="change", id=id, text="Names it", auto="x")
    assert ann.page.headers["location"] == path
    await ann.get("/agents/sales")
    [goal] = ann.data["goals"]
    assert (goal["title"], goal["is_on"]) == ("Names it", True)
    await ann.send("/agents/sales", do="goal", text="Is polite")
    assert ann.page.headers["location"] == "/agents/sales?tab=goals"
    await ann.get("/agents/sales")
    ids = [one["name"] for one in ann.data["goals"]]
    form = {"do": "goals", "auto": "x", "shown": " ".join(ids)}
    await ann.send("/agents/sales", **form, goals=ids[1])
    assert [str(one.id) for one in await goals.of(agent.id)] == [ids[1]]
    await ann.get("/agents/sales")
    # What it has comes first.
    assert [one["is_on"] for one in ann.data["goals"]] == [True, False]
    await ann.send("/agents/sales", do="goal", text=" ")
    assert "1 to 300" in ann.data["problem"] and ann.data["tab"] == "goals"

    bob = await enter(BOB)
    await bob.get(path)
    assert bob.page.status_code == 404
    await bob.get("/agents/sales")
    assert bob.data["goals"] == [] and bob.data["tests"] is None
    await bob.send("/agents/sales", do="goal", text="Mine")
    assert bob.page.status_code == 400
    for wrong in ({"do": "remove", "id": "x"}, {"do": "x", "id": id}, {"do": "change", "id": id}):
        await ann.get("/goals")
        await ann.send("/goals", **wrong)
        assert ann.page.status_code == 400
    await ann.get("/goals")
    await ann.send("/goals", do="remove", id=id)
    await ann.get("/goals")
    assert [one["text"] for one in ann.data["goals"]] == ["Is polite"]
    sent = {"do": "add", "text": "x", "key": "x"}
    assert (await ann.client.post("/goals", data=sent)).status_code == 403


async def test_the_cost_of_a_reading_is_capped(queue, settings, agents, goals):  # noqa: F811
    sales = await make(queue, agents)
    await answered(queue, sales)
    await goals.add(ANN, NUMBER, ["sales"])
    off = settings.model_copy(update={"max_goal_usd": Decimal(0)})
    built = build_agents(ScriptedModel(), queue)
    await Worker(queue, built["assistant"], off, built).start_due()
    cur = await sql(queue, "select count(*) as n from runs where agent = %s", GOAL_CHECKER)
    assert (await cur.fetchone())["n"] == 0


async def test_the_goals_that_come_with_the_tests(queue, agents, goals, settings, capsys):  # noqa: F811
    shipped = load_goals(folder())
    await make(queue, agents)
    inbox = await for_email(queue, ADMIN)
    for _ in range(2):
        await add_goals(settings, ADMIN)
    assert [one.text for one in await goals.of(None)] == shipped["loop"]
    assert [one.text for one in await goals.of(inbox.id)] == shipped["email"]
    sales = await agents.named("sales")
    cases = Cases(queue.pool, folder())
    assert (await goals.of(sales.id), await cases.all(sales.id)) == ([], {})
    # And a copy of the tests for email, which check these goals. What was changed in one stays.
    of_email = {name: one for name, one in load(folder()).items() if one.agent == "email"}
    assert {name: one.case for name, one in (await cases.all(inbox.id)).items()} == of_email
    changed = Case(message=None, email=of_email["email/receipt"].email, expect={"never": ["x"]})
    receipt = {"name": "email/receipt", "was": "email/receipt", "person": ADMIN}
    await cases.save(inbox, body=changed.model_dump_json(), **receipt)
    await add_goals(settings, ADMIN)
    assert (await cases.all(inbox.id))["email/receipt"].case == changed
    assert "sales" not in capsys.readouterr().out
    # What the shipped tests leave to these goals is checked without the application too.
    args = Namespace(folder=None, names=["slack/"])
    _, found = await _cases(settings, args, folder())
    assert [one.text for one in found] == shipped["loop"]
    with pytest.raises(SystemExit, match="may not change any agent"):
        await add_goals(settings, CAROL)


def test_the_goals_that_come_with_the_tests_fit():
    shipped = load_goals(folder())
    assert set(shipped) == {ITSELF, "email", "pull_requests"}
    for texts_ in shipped.values():
        assert len(texts_) <= MOST_GOALS and [_checked_text(one) for one in texts_] == texts_
    assert "goals" not in load(folder())
