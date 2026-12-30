"""The pages on which people write, run and read tests, and mark bad answers.

What runs them is in test_practice.py.
"""

import json
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pages import data, payload, words
from test_agent_pages import (  # noqa: F401
    ADMIN,
    ANN,
    BOB,
    CAROL,
    OTHER,
    agents,
    enter,
    known,
    make,
    setup,
)
from test_custom import sql

from loop_server.evals import Case, Costs, Result, Shown, Verdict, load
from loop_server.goals import Goals
from loop_server.retention import delete_old
from loop_server.scores import Scores, folder
from loop_server.traces import Step

MODEL = "anthropic:claude-sonnet-5-6"


def body(**changes):
    return json.dumps(
        {"why": "It once did not.", "message": "hi", "expect": {"must": ["ok"]}, **changes}
    )


async def add(browser, agent="sales", name="greets", **fields):
    await browser.get(f"/evals/test?agent={agent}")
    return await browser.send(
        "/evals/test", do="save", agent=agent, name=name, **{"body": body(), **fields}
    )


async def rows(queue, query="select * from eval_runs order by seq", *values):
    return await (await sql(queue, query, *values)).fetchall()


async def test_a_builder_writes_changes_and_removes_a_test(queue, agents, enter):  # noqa: F811
    await make(queue, agents)
    ann = await enter(ANN)
    await ann.get("/evals")
    assert [(one["name"], one["tests"]) for one in ann.data["agents"]] == [("sales", 0)]
    await add(ann)
    assert ann.page.headers["location"] == "/evals?agent=sales"
    await ann.get("/evals?agent=sales")
    [shown] = ann.data["tests"]
    assert (shown["name"], shown["is_conversation"], shown["passed"]) == ("greets", False, None)

    await ann.get("/evals/test?agent=sales&name=greets")
    assert json.loads(ann.data["body"])["message"] == "hi" and ann.data["was"] == "greets"
    # What was filled in is not lost.
    wrong = body(expect={})
    await ann.send("/evals/test", do="save", agent="sales", was="greets", name="greets", body=wrong)
    assert ann.page.status_code == 400 and "nothing to check yet" in ann.data["problem"]
    assert ann.data["body"] == wrong
    # One that does not fit what starts the agent.
    mail = {"email": {"sender": "a", "subject": "s", "body": "b"}, "message": None}
    await add(ann, name="mail", body=body(**mail))
    assert "messages or conversations" in ann.data["problem"]

    changed = body(message="hello")
    await ann.get("/evals/test?agent=sales&name=greets")
    await ann.send(
        "/evals/test", do="save", agent="sales", was="greets", name="says-hello", body=changed
    )
    await ann.get("/evals?agent=sales")
    assert [one["name"] for one in ann.data["tests"]] == ["says-hello"]
    await ann.send("/evals/test", do="remove", agent="sales", was="says-hello")
    await ann.get("/evals?agent=sales")
    assert ann.data["tests"] == []


async def test_who_sees_which_tests(queue, agents, enter):  # noqa: F811
    await make(queue, agents)
    ann, bob, carol, admin = [await enter(one) for one in (ANN, BOB, CAROL, ADMIN)]
    await add(ann, body=body(message="a secret"))
    for other in (bob, carol):
        await other.get("/evals")
        assert other.data["agents"] == []
        for path in (
            "/evals?agent=sales",
            "/evals?agent=loop",
            "/evals/test?agent=sales&name=greets",
            "/evals/test?agent=loop&name=slack/remember",
        ):
            await other.get(path)
            assert other.page.status_code == 404 and "a secret" not in words(other.page)
        await other.get("/evals")
        for path, form in (
            ("/evals/test", {"do": "remove", "was": "greets"}),
            ("/evals/run", {}),
        ):
            await other.send(path, agent="sales", **form)
            assert other.page.status_code == 400
    await admin.get("/evals")
    counts = {one["name"]: one["tests"] for one in admin.data["agents"]}
    assert counts == {"loop": len(load(folder())), "sales": 1}
    await admin.get("/evals/test?agent=sales&name=greets")
    assert "a secret" in words(admin.page)


async def test_the_tests_that_come_with_loop(queue, agents, enter):  # noqa: F811
    admin = await enter(ADMIN)
    await admin.get("/evals/test?agent=loop&name=slack/remember")
    shipped = load(folder())["slack/remember"]
    assert Case.model_validate_json(admin.data["body"]) == shipped and admin.data["is_shipped"]
    fields = {"agent": "loop", "was": "slack/remember"}
    await admin.send("/evals/test", do="save", name="slack/remember", body=body(), **fields)
    await admin.get("/evals/test?agent=loop&name=slack/remember")
    assert admin.data["changed_by"] == ADMIN and "hi" in admin.data["body"]
    await admin.send("/evals/test", do="remove", **fields)
    await admin.get("/evals?agent=loop")
    assert admin.data["removed"] == ["slack/remember"]
    await admin.send("/evals/test", do="restore", **fields)
    await admin.get("/evals/test?agent=loop&name=slack/remember")
    assert Case.model_validate_json(admin.data["body"]) == shipped


async def test_running_tests(queue, agents, enter):  # noqa: F811
    await make(queue, agents)
    ann = await enter(ANN)
    await add(ann)
    await add(ann, name="other")
    await ann.get("/evals?agent=sales")
    # Not the model that it judges, as far as there is another one from the same provider.
    assert ann.data["cast"] == {"model": MODEL, "judge": MODEL, "person": MODEL}
    assert set(ann.data["models"]) == {MODEL, OTHER}
    await ann.send("/evals/run", agent="sales", test="greets", judge=OTHER, model=OTHER)
    [run] = await rows(queue)
    assert ann.page.headers["location"] == f"/evals/runs/{run['id']}"
    assert (run["status"], run["asked_by"], list(run["cases"])) == ("waiting", ANN, ["greets"])
    # Only admins choose the model of the agent.
    assert (run["model"], run["judge"]) == (MODEL, OTHER)
    await ann.get(ann.page.headers["location"])
    assert ann.data["run"]["is_going"] and ann.data["run"]["planned"] == 1
    # What was chosen counts for the next time.
    await ann.get("/evals?agent=sales")
    assert ann.data["cast"]["judge"] == OTHER
    await ann.send("/evals/run", agent="sales", judge="openai:nobody-has-this")
    assert ann.page.status_code == 400
    await ann.get("/evals?agent=sales")
    await ann.send(f"/evals/runs/{run['id']}", do="stop")
    assert (await rows(queue))[0]["status"] == "stopped"
    bob = await enter(BOB)
    await bob.get(f"/evals/runs/{run['id']}")
    assert bob.page.status_code == 404
    await bob.get("/evals/runs/x")
    assert bob.page.status_code == 404


async def test_a_change_is_tested_before_it_is_saved(queue, agents, enter):  # noqa: F811
    agent = await make(queue, agents)
    ann = await enter(ANN)
    await ann.get("/agents/sales")
    form = setup(agent, instructions="Be kind.")
    await ann.send("/agents/sales", agree=False, **form)
    assert payload(ann.page)["page"] == "review" and ann.data["can_try"]
    await ann.get("/agents/sales")
    await ann.send("/agents/sales", **{**form, "try": "yes"})
    assert "has no tests yet" in ann.data["problem"] and ann.data["instructions"] == "Be kind."
    await add(ann)
    await ann.get("/agents/sales")
    await ann.send("/agents/sales", **{**form, "try": "yes"})
    [run] = await rows(queue)
    assert run["candidate"]["setup"]["instructions"] == "Be kind."
    assert "key" not in run["candidate"]["form"]
    await ann.get(ann.page.headers["location"])
    assert ann.data["run"]["compares"] and ann.data["run"]["planned"] == 2
    assert (await agents.named("sales")).instructions != "Be kind."

    # From there it is saved as from the agent's own page.
    left = {}
    assert ["do", "setup"] in ann.data["save"]
    for name, value in ann.data["save"]:
        left.setdefault(name, []).append(value)
    await ann.send("/agents/sales", **left)
    assert (await agents.named("sales")).instructions == "Be kind."
    await ann.get("/agents/sales")
    watch = {"triggers": "pulls", "repositories": "acme/shop"}
    await ann.send("/agents/sales", **{**form, **watch, "try": "yes"})
    assert ann.page.status_code == 400


async def test_a_version_is_tested_against_the_one_in_use(queue, agents, enter):  # noqa: F811
    await make(queue, agents)
    await make(queue, agents, instructions="Be kind.")
    ann = await enter(ANN)
    await ann.get("/agents/sales")
    await ann.send("/agents/sales", number="1", **{"try": "yes"})
    assert "has no tests yet" in ann.data["problem"] and ann.data["tab"] == "versions"
    await add(ann)
    for wrong in ("0", "2", "x"):
        await ann.get("/agents/sales")
        await ann.send("/agents/sales", number=wrong, **{"try": "yes"})
        assert ann.page.status_code == 400
    await ann.get("/agents/sales")
    await ann.send("/agents/sales", number="1", **{"try": "yes"})
    [run] = await rows(queue)
    assert run["candidate"]["setup"]["instructions"].startswith("Look up orders.")
    await ann.get(ann.page.headers["location"])
    assert ann.data["earlier"] == "1" and ann.data["run"]["compares"]
    await ann.send("/agents/sales", **dict(ann.data["save"]))
    assert (await agents.named("sales")).instructions.startswith("Look up orders.")


async def test_a_test_saves_by_itself(queue, agents, enter):  # noqa: F811
    await make(queue, agents)
    ann = await enter(ANN)
    await add(ann)
    form = {"do": "save", "agent": "sales", "was": "greets", "auto": str(uuid4())}
    await ann.get("/evals/test?agent=sales&name=greets")
    await ann.send("/evals/test", **form, name="Greets-All", body=body())
    assert ann.page.headers["location"] == "/evals/test?agent=sales&name=greets-all"
    await ann.get(ann.page.headers["location"])
    await ann.send("/evals/test", **{**form, "was": "greets-all"}, name="greets-all", body="{}")
    assert ann.page.status_code == 400 and payload(ann.page)["page"] == "note"


async def keep(queue, *results, cases=None, model="openai:x"):
    models, costs = (model, "openai:judge", "openai:person"), Costs(Decimal("0.5"), Decimal("0.25"))
    cases = cases or load(folder())
    return await Scores(queue.pool).keep(cases, results, costs, datetime.now(UTC), models)


async def test_results_and_whether_people_agree(queue, agents, enter):  # noqa: F811
    goal = ("Names <b>no</b> date", Verdict(met=False, reason="It did.\0"))
    first = await keep(
        queue,
        Result("email/receipt"),
        Result("email/receipt", ["Expected skip, got draft."], "Hello\0 there"),
        Result("email/missing-price"),
        Result("email/thanks-only", ["The plan"], void=True),
    )
    step = Step("tool", "Ask an agent", now := datetime.now(UTC), now, facts=[("Got back", "x\0")])
    turns = [Shown("Hi\0", "Hello", steps=[step.plain()])]
    second = await keep(queue, Result("email/missing-price", ["One"], verdicts=[goal], turns=turns))
    runs = await Scores(queue.pool).runs()
    assert [(run.passed, run.cases, run.void) for run in runs] == [(0, 1, 0), (1, 2, 1)]

    admin = await enter(ADMIN)
    await admin.get("/evals")
    [itself] = admin.data["agents"]
    assert (itself["passed"], len(itself["failed"])) == (0, 2) and itself["run"]
    await admin.get("/evals?agent=loop")
    last = {one["name"]: one["passed"] for one in admin.data["tests"]}
    assert last["email/receipt"] is False and last["email/missing-price"] is False
    assert last["email/thanks-only"] is None
    await admin.get(f"/evals/runs/{first}")
    assert "Hello there" in words(admin.page) and admin.data["run"]["cost"] == "$0.75"

    await admin.get(f"/evals/runs/{second}")
    assert "<b>no" not in admin.page.text and "Names <b>no" in words(admin.page)
    [shown] = admin.data["tests"]
    [result] = shown["results"]
    [turn] = result["turns"]
    assert (turn["said"], turn["is_text"], turn["answer"]) == ("Hi", False, "Hello")
    [step] = turn["steps"]
    assert (step["name"], step["time"]) == ("Ask an agent", "0.0 s")
    assert step["facts"] == [{"what": "Got back", "text": "x"}]
    # A result from before this was kept shows what its test asks.
    await admin.get(f"/evals/runs/{first}")
    old = {one["name"]: one["results"] for one in admin.data["tests"]}["email/receipt"]
    [turn] = next(one["turns"] for one in old if one["turns"])
    assert turn["said"].startswith("From ") and turn["is_text"] and turn["answer"] == "Hello there"
    # It passed in the run before.
    assert (result["was"], result["verdicts"][0]["agrees"]) == (True, None)
    path = f"/evals/runs/{second}"
    await admin.send(path, do="disagree", place="0", goal="0")
    await admin.get(path)
    [result] = admin.data["tests"][0]["results"]
    assert result["verdicts"][0]["agrees"] is False
    assert (admin.data["agreed"], admin.data["rated"]) == (0, 1)
    await admin.send(path, do="agree", place="0", goal="0")
    await admin.get("/evals?agent=loop")
    assert admin.data["agreement"] == [{"judge": "judge", "agreed": 1, "rated": 1}]
    for wrong in ({"goal": "1"}, {"place": "-1"}, {"do": "x"}):
        await admin.send(path, **{"do": "agree", "place": "0", "goal": "0", **wrong})
        assert admin.page.status_code == 400
        await admin.get(path)


async def ended(queue, message, output, person=ANN, agent="assistant", thread=None):
    run = await queue.enqueue(message, thread, requested_by=person, agent=agent)
    await sql(
        queue,
        "update runs set status = 'succeeded', finished_at = now(), output = %s where id = %s",
        output,
        run.id,
    )
    return run


async def test_a_bad_answer_becomes_a_test(queue, agents, enter):  # noqa: F811
    agent = await make(queue, agents)
    sender = "From Ann (ann@acme.test, timezone UTC):\n"
    first = await ended(queue, f"{sender}Two mugs?", "18 euros.", agent=agent.key)
    run = await ended(
        queue, f"{sender}And three?", "20 euros.", agent=agent.key, thread=first.thread_id
    )
    ann, bob, carol, admin = [await enter(one) for one in (ANN, BOB, CAROL, ADMIN)]
    page = f"/conversations/{run.thread_id}?run={run.id}"
    await ann.get(page)
    assert [one["can_test"] for one in ann.data["turns"]] == [True, True]
    about = {"thread": str(run.thread_id), "run": str(run.id)}
    await ann.send("/evals/bad", do="mark", note=" ", **about)
    assert ann.page.status_code == 400
    await ann.get(page)
    await ann.send("/evals/bad", do="mark", note="Three cost 27.", **about)
    # Admins see it, and whoever marked it.
    for one in (ann, admin):
        await one.get("/evals")
        [bad] = one.data["bad"]
        assert (bad["note"], bad["agent"], bad["can_test"]) == ("Three cost 27.", "sales", True)
    await ann.get(page)
    await ann.send("/evals/bad", do="test", note="Three cost 27.", **about)
    # It is there at once, with a name from what was asked.
    link = ann.page.headers["location"]
    assert link == "/evals/test?agent=sales&name=and-three"
    await ann.get(link)
    draft = json.loads(ann.data["body"])
    assert ann.data["agent"] == "sales" and draft["why"] == "Three cost 27."
    assert draft["got"] == "20 euros." and draft["message"] == (
        "Earlier in this conversation:\nPerson: Two mugs?\nYou: 18 euros.\n\n"
        f"Now:\n{sender}And three?"
    )
    assert draft["expect"] == {"must": ["Does not repeat this mistake: Three cost 27."]}
    await bob.get(link)
    assert bob.page.status_code == 404
    await bob.get("/evals")
    await bob.send("/evals/bad", do="mark", note="x", **about)
    assert bob.page.status_code == 400
    await ann.get("/evals")
    assert ann.data["bad"] == [] and ann.data["agents"][0]["tests"] == 1

    # Someone who can change nothing can still say that an answer was bad.
    run = await ended(queue, "Hi", "Go away", CAROL)
    page = f"/conversations/{run.thread_id}?run={run.id}"
    await carol.get(page)
    assert not carol.data["turns"][0]["can_test"]
    about = {"thread": str(run.thread_id), "run": str(run.id)}
    await carol.send("/evals/bad", do="mark", note="Rude", **about)
    assert carol.page.headers["location"] == page
    await carol.get("/evals")
    [bad] = carol.data["bad"]
    assert not bad["can_test"]
    await carol.send("/evals/bad", do="test", id=bad["id"])
    assert carol.page.status_code == 400
    await admin.get("/evals")
    await admin.send("/evals/bad", do="test", id=bad["id"])
    assert admin.page.headers["location"] == "/evals/test?agent=loop&name=hi"
    await carol.get("/evals")
    assert carol.data["bad"] == []
    await ended(queue, "Hi", "Go away", CAROL)
    await carol.get(page)
    await carol.send("/evals/bad", do="mark", note="Rude", **about)
    await carol.get("/evals")
    await carol.send("/evals/bad", do="settle", id=carol.data["bad"][0]["id"])
    await admin.get("/evals")
    assert admin.data["bad"] == []


async def test_a_test_is_only_a_message_and_the_goals_of_the_agent(queue, agents, enter):  # noqa: F811
    await make(queue, agents)
    ann = await enter(ANN)
    alone = json.dumps({"message": "Where's my order 1042, please?"})
    await add(ann, name="", body=alone)
    assert ann.page.status_code == 400 and "nothing to check yet" in ann.data["problem"]
    goals = Goals(queue.pool)
    ids = [str(await goals.add(ANN, text, ["sales"])) for text in ("Is brief", "Is right")]
    for name in ("wheres-my-order-1042-please", "wheres-my-order-1042-please-2"):
        await add(ann, name="", body=alone)
        assert ann.page.headers["location"] == "/evals?agent=sales"
        await ann.get(f"/evals/test?agent=sales&name={name}")
        assert ann.page.status_code == 200
    assert [one["value"] for one in ann.data["goals"]] == ids and ann.data["can_talk"]
    # Which goals it checks is for them to choose.
    some = json.dumps({"conversation": {"wants": "A refund."}, "goals": ids[1:]})
    await add(ann, name="refund", body=some)
    await ann.get("/evals/test?agent=sales&name=refund")
    assert json.loads(ann.data["body"])["goals"] == ids[1:]
    await add(ann, name="", body=json.dumps({"message": "hi", "goals": []}))
    assert ann.page.status_code == 400
    await ann.get("/evals?agent=sales")
    kinds = {one["name"]: one["is_conversation"] for one in ann.data["tests"]}
    assert ann.data["goals"] == 2 and kinds["refund"] and sum(kinds.values()) == 1
    await ann.send("/evals/run", agent="sales")
    [run] = await rows(queue)
    assert [one["id"] for one in run["goals"]] == ids and len(run["cases"]) == 3


async def test_old_results_from_real_work_lose_their_text(queue):
    names = "private/real", "email/receipt"
    cases = load(folder())
    cases[names[0]] = cases[names[1]]
    run = await keep(
        queue,
        *(Result(name, ["Bad"], "Dear Ann", turns=[Shown("Hi")]) for name in names),
        cases=cases,
    )
    await sql(queue, "update eval_runs set finished_at = now() - interval '40 days'")
    await delete_old(queue.pool, 30)
    results = await Scores(queue.pool).results(run)
    texts = {one.name: (one.outcome, one.answer, len(one.turns)) for one in results}
    assert texts == {names[0]: ("failed", "", 0), names[1]: ("failed", "Dear Ann", 1)}


@pytest.mark.parametrize("path", ["/evals", "/evals/test?agent=loop", "/evals/runs/x"])
async def test_nobody_gets_in_without_signing_in(enter, path):  # noqa: F811
    ann = await enter(ANN)
    ann.client.cookies.clear()
    page = await ann.client.get(path)
    assert page.status_code == 401 and data(page)["link"].startswith("/sign-in?then=%2Fevals")
