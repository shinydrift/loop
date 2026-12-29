"""The pages on what agents ask each other, what loop suggests, and how the practice cases went."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pages import data, key, payload, words
from scripted import ScriptedModel
from test_asking import asker, make_agent, one_at_a_time  # noqa: F401
from test_asking import make_worker as with_agents
from test_custom import sql
from test_dreams import FROM, NOTE, WHY, dream, dreams, shared, suggestions, wrote  # noqa: F401  # noqa: F401
from test_dreams import make_worker as at_night
from test_health import ADMIN, MEMBER, ran, took
from test_ui import ALICE, BOB, as_admin, browser, enter, google  # noqa: F401
from test_worker import finish, serving

from loop_server import between as between_agents
from loop_server.between import Between
from loop_server.evals import Costs, Result, Verdict, load
from loop_server.memory import Memory
from loop_server.retention import delete_old
from loop_server.roles import Roles
from loop_server.scores import Scores, folder


async def passed_on(queue, asker_run, agent="handbook", ago=timedelta(), **values):
    """A question that loop passed on, which took 3 seconds and cost 20 cents."""
    run = await ran(queue, *took(3, values.get("status", "succeeded"), 0.2), ago=ago, **values)
    await sql(
        queue,
        "update runs set asked_by = %s, agent = %s, message = %s, output = 'Five <b>' "
        "where id = %s",
        *(asker_run.id, agent, f"{FROM}How many days?", run.id),
    )
    return run


async def test_a_real_question_between_agents(queue, one_at_a_time, browser):  # noqa: F811
    await make_agent(queue, "handbook")
    run = await queue.enqueue(f"{FROM}How many days?", requested_by=BOB)
    async with serving(with_agents(queue, one_at_a_time, asker(), asker())):
        await finish(queue, run)
    [pair], [asked], more = await Between(queue.pool).look(MEMBER)
    assert (pair.asker, pair.agent, pair.times, pair.failed) == ("loop", "handbook", 1, 0)
    assert (asked.question, asked.outcome, asked.person) == (
        "How many days carry over?",
        "Done",
        BOB,
    )
    assert asked.answer and (asked.thread_id, asked.turn, more) == (run.thread_id, run.id, None)

    await enter(browser, queue, BOB)
    page = await browser.get("/between")
    assert "How many days carry over?" in words(page) and data(page)["agents"] == ["handbook"]
    [shown] = data(page)["asked"]
    assert (await browser.get(shown["link"])).status_code == 200


async def test_who_asked_whom(queue, browser, monkeypatch):  # noqa: F811
    monkeypatch.setattr(between_agents, "PAGE", 2)
    run = await queue.enqueue("hello", requested_by=BOB)
    for agent in ("handbook", "handbook", "orders"):
        await passed_on(queue, run, agent)
    await passed_on(queue, run, status="failed", requested_by=ALICE)
    await passed_on(queue, run, ago=timedelta(days=8))
    between = Between(queue.pool)
    pairs, asked, more = await between.look(ADMIN)
    assert [(p.agent, p.times, p.failed, p.typical, round(p.cost, 2)) for p in pairs] == [
        ("handbook", 3, 1, 3, 0.6),
        ("orders", 1, 0, 3, 0.2),
    ]
    assert (len(asked), asked[0].seconds, asked[0].cost) == (2, 3, 0.2)
    _, older, more = await between.look(ADMIN, before=more)
    _, oldest, end = await between.look(ADMIN, before=more)
    assert (len(older), len(oldest), end) == (2, 1, None)
    assert [one.agent for one in (await between.look(ADMIN, "orders"))[1]] == ["orders"]
    # Others see what was asked for them.
    own, _, _ = await between.look(MEMBER)
    assert sum(pair.times for pair in own) == 3 and not any(pair.failed for pair in own)

    assert (await browser.get("/between")).status_code == 401
    await enter(browser, queue, BOB)
    page = await browser.get("/between")
    assert "Five <b>" in words(page) and "Five <b>" not in page.text
    assert data(page)["more"].startswith("/between?before=")
    page = await browser.get("/between", params={"agent": "nobody", "before": "x" * 30})
    assert data(page)["pairs"] == [] and data(page)["asked"] == []


async def test_a_suggestion_is_approved_on_its_page(
    queue,
    settings,
    dreams,  # noqa: F811
    shared,  # noqa: F811
    browser,  # noqa: F811
):
    settings = settings.model_copy(update={"max_dream_usd": Decimal(50), "max_day_usd": 500})
    source = await wrote(queue, "a shorter list please", person=ALICE)
    [first] = await dream(queue, settings, dreams, shared, ("suggest_note", {"text": NOTE}))
    assert first.status == "waiting"

    await Roles(queue.pool).give(BOB, "builder", "test")
    await enter(browser, queue, BOB)
    page = await browser.get("/suggestions")
    assert NOTE not in words(page) and data(page)["findings"] == []
    # Someone else's, even with a key of their own.
    other = {"key": key(await browser.get("/agents")), "id": str(first.id)}
    page = await browser.post("/suggestions", data={**other, "answer": "approve"})
    assert page.status_code == 404

    await enter(browser, queue, ALICE)
    page = await browser.get("/suggestions")
    [shown] = data(page)["waiting"]
    assert NOTE in shown["shown"] and WHY in shown["why"]
    assert shown["link"] == f"/conversations/{source.thread_id}?run={source.id}"
    form = {"key": key(page), "id": str(first.id), "answer": "approve"}
    for wrong, status in (
        ({"key": "x"}, 403),
        ({"id": "x"}, 404),
        ({"id": str(source.id)}, 404),
        ({"answer": "maybe"}, 400),
    ):
        assert (await browser.post("/suggestions", data=form | wrong)).status_code == status
    assert await Memory(queue.pool).notes(ALICE) == []
    page = await browser.post("/suggestions", data=form)
    assert (page.status_code, page.headers["location"]) == (303, "/suggestions")
    assert data(await browser.get("/suggestions"))["decided"][0]["status"] == "approved"
    # A second answer changes nothing.
    await browser.post("/suggestions", data=form | {"answer": "decline"})
    worker = at_night(queue, settings, ScriptedModel(), shared)
    assert await worker.suggestions.save_next()
    page = await browser.get("/suggestions")
    assert data(page)["decided"][0]["status"] == "saved" and data(page)["waiting"] == []
    assert [note.text for note in await Memory(queue.pool).notes(ALICE)] == [NOTE]


async def test_declining_and_what_people_ran_into(
    queue,
    settings,
    dreams,  # noqa: F811
    shared,  # noqa: F811
    browser,  # noqa: F811
):
    settings = settings.model_copy(update={"max_dream_usd": Decimal(50), "max_day_usd": 500})
    await wrote(queue, "a shorter list please", person=ALICE)
    [one] = await dream(queue, settings, dreams, shared, ("suggest_note", {"text": NOTE}))
    await sql(
        queue,
        "insert into findings (id, run_id, call_id, about, text) "
        "values (gen_random_uuid(), %s, 'c', 'handbook', 'No <i>refunds</i> in it.')",
        one.run_id,
    )
    await as_admin(browser, queue)
    page = await browser.get("/suggestions")
    assert "No <i>refunds" in words(page) and "<i>refunds" not in page.text
    await browser.post(
        "/suggestions", data={"key": key(page), "id": str(one.id), "answer": "decline"}
    )
    assert data(await browser.get("/suggestions"))["decided"][0]["status"] == "declined"
    assert await Memory(queue.pool).notes(ALICE) == []


def result(name, *problems, text="", void=False, verdicts=()):
    return Result(name, list(problems), text, void, list(verdicts))


@pytest.fixture
def scores(queue):
    return Scores(queue.pool)


async def keep(scores, *results, model="anthropic:claude-opus-5-6", rename=None):
    cases = load(folder())
    if rename:
        cases[rename] = cases["email/receipt"]
    costs, models = Costs(Decimal("0.5"), Decimal("0.25")), (model, "openai:judge", "openai:person")
    return await scores.keep(cases, results, costs, datetime.now(UTC), models)


async def test_results_of_practice_cases(queue, scores, browser):  # noqa: F811
    await as_admin(browser, queue)
    assert data(await browser.get("/evals"))["runs"] == []

    answers = [("Names <b>no</b> date", Verdict(met=False, reason="It did.\0"))]
    first = await keep(
        scores,
        result("email/receipt"),
        result("email/receipt", "Expected skip, got draft.", text="Hello\0 there"),
        result("email/missing-price", "One", verdicts=answers),
        result("email/thanks-only", void=True),
    )
    await keep(scores, result("email/missing-price"), model="openai:newer")
    newer, older = await scores.runs()
    assert (older.passed, older.cases, older.void, older.cost_usd) == (0, 2, 1, 0.75)
    assert (newer.passed, newer.cases, newer.model) == (1, 1, "openai:newer")
    assert [one.outcome for one in await scores.results(first)] == [
        "failed",
        "failed",
        "void",
        "passed",
    ]
    # By the last time that each was run.
    [email] = await scores.standings()
    assert (email.agent, email.passed, email.cases) == ("email", 1, 2)
    assert email.failing == ["email/receipt"]

    page = await browser.get("/evals", params={"run": str(first)})
    assert "Names <b>no" in words(page) and "Hello there" in words(page)
    assert "<b>no" not in page.text
    [missed] = [one for one in data(page)["results"] if one["verdicts"]]
    assert (missed["met"], missed["verdicts"][0]["reason"]) == (0, "It did.")
    assert "Hello there" not in words(await browser.get("/evals", params={"run": "x"}))
    await enter(browser, queue, BOB)
    page = await browser.get("/evals")
    assert page.status_code == 403 and "Hello there" not in words(page)
    # Without this, the menu does not have the page.
    assert payload(page)["visitor"]["is_admin"] is False


async def test_old_results_from_real_work_lose_their_text(queue, scores):
    names = "private/real", "email/receipt"
    run = await keep(
        scores, *(result(name, "Bad", text="Dear Ann") for name in names), rename=names[0]
    )
    await sql(queue, "update eval_runs set finished_at = now() - interval '40 days'")
    await delete_old(queue.pool, 30)
    texts = {one.name: (one.outcome, one.answer) for one in await scores.results(run)}
    assert texts == {names[0]: ("failed", ""), names[1]: ("failed", "Dear Ann")}
