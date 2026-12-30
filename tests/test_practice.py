"""Tests of people's own agents, of handoffs and approvals, and runs asked for in the application.

They share the throwaway database with test_evals.py, so they cannot run beside it.
"""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import pytest
import yaml
from langchain_core.tools import StructuredTool
from scripted import PRICE, ScriptedModel
from test_custom import sql
from test_evals import FOLDER, Judge
from test_simulated import KEPT, Lines, case

from loop_server.cases import Cases
from loop_server.custom import CustomAgents, Refused
from loop_server.evals import (
    BadCase,
    Case,
    Reach,
    Subject,
    alone,
    evaluate,
    load,
    made_up,
    message_for,
)
from loop_server.goals import Goals
from loop_server.guard import Access
from loop_server.knowledge import Entry
from loop_server.loom import make_loom
from loop_server.models import Models
from loop_server.practice import Cast, Practice, Runner, with_change
from loop_server.retention import delete_old
from loop_server.scores import Scores

ANN, BOB = "ann@acme.test", "bob@acme.test"
ASKS = {"ask_agent": {"name": "handbook", "question": "How long?"}}


class Teller(ScriptedModel):
    """Keeps all that it was told."""

    seen: list[str] = []

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen.append("\n".join(message.text for message in messages))
        return super()._generate(messages, stop, run_manager, **kwargs)


async def score(settings, model, cases, judge=None, played=(), **options):
    played = Lines(lines=list(played), seen=[])
    models = iter([model, judge or Judge(seen=[]), played])
    cases = {name: Case.model_validate({"why": "w", **case}) for name, case in cases.items()}
    results, costs = await evaluate(
        cases, settings, settings, lambda _: next(models), Decimal(50), **options
    )
    return {(one.name, one.side): one for one in results}, costs, played


async def test_an_agent_of_someone_is_tested_as_it_is_and_as_it_would_be(queue, settings):
    now = made_up("orders", "Be brief.", ["github", "loom", "knowledge", "linear"])
    changed = with_change(now, {"instructions": "Be kind.", "tools": ["github"], "skills": []})
    issue = StructuredTool.from_function(
        lambda title: pytest.fail("It reached the real system."),
        name="linear__create_issue",
        description="Open an issue.",
    )

    class Connected:
        async def tools_for(self, wanted):
            return [(issue, Access.ASK)] if "linear" in wanted else []

    fact = Entry("1", "Mugs cost 9 euros.", BOB, datetime.now(UTC))
    reach = Reach(
        connected=Connected(),
        business=make_loom(settings.model_copy(update={"loom_url": "http://nowhere.invalid"})),
        knows={now.id: [fact]},
    )
    model = Teller(
        steps=["linear__create_issue"], args={"title": "Broken mug"}, offered=[], seen=[]
    )
    judge = Judge(seen=[])
    given = {
        "message": "Report the broken mug",
        "systems": "Linear holds the project SHOP.",
        "approves": "yes",
        "expect": {"tools": ["linear__create_issue"], "must": ["fine"]},
    }
    results, costs, played = await score(
        settings,
        model,
        {"a": given},
        judge,
        ['{"id": "SHOP-1"}'],
        subject=Subject(now, changed),
        reach=reach,
    )
    assert results["a", "now"].problems == []
    assert [verdict.met for _, verdict in results["a", "now"].verdicts] == [True]
    # With the change it has no such tool any more.
    assert results["a", "changed"].problems == ["Did not use linear__create_issue."]
    told = "\n".join(model.seen)
    assert "Mugs cost 9 euros." in told and "Be brief." in told and "Be kind." in told
    assert "From Sam Lee (sam@acme.example, timezone Asia/Kolkata):\nReport" in told
    assert "add_knowledge" in model.offered or "github__list_issues" in model.offered
    # The model that stands in knows what the system holds, and what was asked of it.
    [asked] = played.seen
    assert "project SHOP" in asked[0].text and "Broken mug" in asked[1].text
    assert "Mugs cost 9 euros." in judge.seen[0] and "project SHOP" in judge.seen[0]
    assert "SHOP-1" in judge.seen[0]
    # The stand-in and the judge count apart from the agent.
    assert costs.simulation == 2


async def test_the_tests_of_an_agent_have_to_fit_it(settings):
    agent = made_up("orders", "x", [])
    email = {"email": {"sender": "a@x.example", "subject": "s", "body": "b"}}
    for given, why in (
        ({**email, "expect": {"outcome": "draft"}}, "messages or conversations"),
        ({"message": "hi", "skills": ["x"], "expect": {"must": ["a"]}}, "tests of loop itself"),
    ):
        with pytest.raises(BadCase, match=why):
            await score(settings, ScriptedModel(), {"a": given}, subject=Subject(agent))


async def test_an_agent_for_email_gets_emails(queue, settings):
    agent = made_up("inbox", "Draft replies.", [])
    agent = with_change(
        agent, {"instructions": "Draft.", "tools": [], "skills": [], "watch_inbox": True}
    )
    model = ScriptedModel(steps=["write_draft"], args={"body": "Yes, on Monday."})
    given = {
        "email": {"sender": "Ann <a@x.example>", "subject": "S", "body": "B"},
        "expect": {"outcome": "draft", "contains": ["monday"]},
    }
    results, *_ = await score(settings, model, {"a": given}, subject=Subject(agent))
    assert results["a", "now"].problems == []


async def test_a_handoff(queue, settings):
    model = Teller(steps=["ask_agent"], args_of=ASKS, seen=[])
    helper = {"name": "handbook", "instructions": "Say 30 days."}
    judge = Judge(seen=[])
    given = {"message": "How long can I return it?", "agents": [helper]}
    results, *_ = await score(
        settings,
        model,
        {
            "asks": {**given, "expect": {"asks": ["handbook"], "must": ["ok"]}},
            "alone": {"message": "Hi", "expect": {"tools": ["remember"]}},
        },
        judge,
    )
    assert results["asks", "now"].problems == []
    assert any("Say 30 days." in seen and "How long?" in seen for seen in model.seen)
    # In the other case, nobody is there to be asked.
    others = [seen for seen in model.seen if seen.endswith("Hi") or "\nHi" in seen]
    assert others and not any("handbook (no tools)" in seen for seen in others)

    results, *_ = await score(
        settings, ScriptedModel(), {"no": {**given, "expect": {"asks": ["handbook"]}}}
    )
    assert results["no", "now"].problems == ["Did not ask handbook."]


async def test_the_teams_own_agents_can_be_asked(queue, settings):
    model = Teller(steps=["ask_agent"], args_of=ASKS, seen=[])
    given = {"message": "?", "agents": [{"name": "handbook"}], "expect": {"asks": ["handbook"]}}
    with pytest.raises(BadCase, match="the team has no agent handbook"):
        await score(settings, model, {"a": given})
    team = {"handbook": made_up("handbook", "You know the rules.", [])}
    results, *_ = await score(settings, model, {"a": given}, reach=Reach(team=team))
    assert results["a", "now"].problems == []
    assert any("You know the rules." in seen for seen in model.seen)


@pytest.mark.parametrize("answer", ["yes", "no", None])
async def test_what_the_person_says_when_asked(queue, settings, answer):
    args = {"name": "haiku", "instructions": "Write one.", "tools": []}
    model = Teller(steps=["save_agent"], args=args, seen=[])
    given = {"message": "Make it", "role": "builder", "expect": {"tools": ["save_agent"]}}
    if answer:
        given["approves"] = answer
    results, *_ = await score(settings, model, {"a": given}, repeat=2)
    result, told = results["a", "now"], "\n".join(model.seen)
    if answer is None:
        assert not result.problems and '"instructions": "Write one."' in result.text
        assert "```json" in result.turns[0].answer
    elif answer == "yes":
        # Both times, as the second one does not find the agent of the first.
        assert not result.problems and result.text.startswith("answer 1")
        assert "declined" not in told and told.count("Saved") >= 2
    else:
        assert result.problems == ["Did not use save_agent."] and "declined this" in told


async def test_a_conversation_goes_on_after_a_yes(queue, settings):
    args = {"name": "haiku", "instructions": "Write one.", "tools": []}
    agent = ScriptedModel(steps=["save_agent"], args=args)
    given = {**case(), "role": "builder", "approves": "yes"}
    judge = Lines(lines=[f"1: yes\n{KEPT}"], seen=[])
    results, *_ = await score(settings, agent, {"a": given}, judge, ["Make it.\n[done]"])
    assert results["a", "now"].problems == [] and "(save_agent)" in results["a", "now"].text


def test_new_fields_are_checked():
    message = {"why": "w", "message": "hi"}
    with pytest.raises(ValueError, match="cannot ask nobody"):
        Case.model_validate({**message, "expect": {"asks": ["nobody"]}})
    with pytest.raises(ValueError):
        Case.model_validate({**message, "approves": "maybe", "expect": {"must": ["a"]}})
    told = "From Ann (a@x.example, timezone UTC):\nhi"
    given = Case.model_validate({"why": "w", "message": told, "expect": {"must": ["a"]}})
    assert message_for(given) == told


# What the application keeps.


def body(**changes):
    given = {"why": "w", "message": "hi", "expect": {"must": ["ok"]}, **changes}
    return Case.model_validate(given).model_dump_json()


async def test_shipped_tests_can_be_changed_and_removed(queue):
    cases = Cases(queue.pool, FOLDER)
    shipped = load(FOLDER)
    assert list(await cases.all(None)) == sorted(shipped)
    name = "slack/remember"
    await cases.save(None, name, body(), ANN, was=name)
    now = (await cases.all(None))[name]
    assert (now.case.message, now.is_shipped, now.changed_by) == ("hi", True, ANN)
    await cases.remove(None, name, ANN)
    assert name not in await cases.all(None) and await cases.removed() == [name]
    await cases.restore(None, name)
    assert (await cases.all(None))[name].case == shipped[name]
    # A new name takes the file out, so that there are not two.
    await cases.save(None, "slack/note", body(), ANN, was=name)
    there = await cases.all(None)
    assert "slack/note" in there and name not in there
    for wrong, name, was in (
        (body(), "Not a name!", ""),
        (body(), "slack/note", ""),
        (body(), "x", "gone"),
        ('{"why": "w"}', "x", ""),
        ("[", "x", ""),
    ):
        with pytest.raises(Refused):
            await cases.save(None, name, wrong, ANN, was)


async def test_every_shipped_test_survives_the_form(queue):
    """The application sends the whole test back, also what was not touched."""
    cases = Cases(queue.pool, FOLDER)
    for name, given in load(FOLDER).items():
        await cases.save(None, name, given.model_dump_json(), ANN, was=name)
        assert (await cases.all(None))[name].case == given


@pytest.fixture
def ask(queue, settings):
    settings = settings.model_copy(update={"max_eval_usd": Decimal(50)})
    made = []

    def model(used):
        made.append(used.model)
        return {
            "scripted": lambda: ScriptedModel(steps=["remember"], args={"note": "x"}),
            "judge": lambda: Judge(seen=[]),
        }[used.model]()

    prices = {**settings.prices, "judge": PRICE}
    models = Models(settings.model_copy(update={"prices": prices}), model)
    return (
        Practice(queue.pool, models.settings, models),
        Runner(queue.pool, models.settings, models),
        made,
    )


CAST = Cast("scripted", "judge", "scripted")
ONE = {"a": Case.model_validate({"why": "w", "message": "hi", "expect": {"must": ["fine"]}})}


async def test_a_run_from_the_application(queue, ask):
    practice, runner, _ = ask
    scores = Scores(queue.pool)
    bad = {"b": Case.model_validate({"why": "w", "message": "?", "expect": {"must": ["bad"]}})}
    id = await practice.start(ANN, None, ONE | bad, CAST)
    waiting = await scores.run(id)
    assert (waiting.status, waiting.planned, waiting.results, waiting.asked_by) == (
        "waiting",
        2,
        0,
        ANN,
    )
    # The command line has its turn.
    async with alone(queue.pool.conninfo) as is_alone:
        assert is_alone and not await runner.run_next()
    assert await runner.run_next() and not await runner.run_next()
    run = await scores.run(id)
    assert (run.status, run.passed, run.cases, run.results) == ("done", 1, 2, 2), run.problem
    # Two calls for each answer, and one for each judge.
    assert run.cost_usd == 6 and await practice.left_today(ANN) == 44
    failed, _ = await scores.results(id)
    assert failed.name == "b" and failed.verdicts == [["bad", False, "it is bad"]]
    assert (await scores.last(None))["a"].passed

    assert await scores.rate(id, failed.place, 0, ANN, False)
    assert await scores.rate(id, failed.place, 0, BOB, True)
    assert not await scores.rate(id, failed.place, 1, ANN, True)
    assert not await scores.rate(id, 99, 0, ANN, True)
    assert await scores.agreement(None) == {"judge": (1, 2)}
    assert await scores.ratings(id, ANN) == {(failed.place, 0): False}

    await sql(queue, "update eval_runs set finished_at = now() - interval '40 days'")
    await delete_old(queue.pool, 30)
    kept = await (await sql(queue, "select cases, goals, candidate from eval_runs")).fetchone()
    assert (kept["cases"], kept["goals"]) == ({}, [])
    assert {one.answer for one in await scores.results(id)} == {""}


async def test_a_change_is_compared_with_the_agent_as_it_is(queue, ask):
    practice, runner, _ = ask
    agents = CustomAgents(queue.pool)
    await agents.roles.give(ANN, "builder", "test")
    run_id = (await queue.enqueue("make", requested_by=ANN)).id
    agent = await agents.save(
        run_id, {"name": "notes", "instructions": "Be brief.", "tools": ["remember"]}
    )
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")
    given = {
        "a": Case.model_validate({**yaml.safe_load(body()), "expect": {"tools": ["remember"]}})
    }
    setup = {"instructions": "Be kind.", "tools": [], "skills": []}
    id = await practice.start(ANN, agent, given, CAST, {"form": {}, "setup": setup})
    assert await runner.run_next()
    run = await Scores(queue.pool).run(id)
    assert (run.status, run.passed, run.cases) == ("done", 1, 1), run.problem
    assert (run.changed_passed, run.changed_cases, run.agent_id) == (0, 1, agent.id)
    assert {one.agent for one in await Scores(queue.pool).results(id)} == {"notes"}
    # Nothing of it is in the live database.
    assert (await agents.named("notes")).instructions == "Be brief."
    assert await (await sql(queue, "select 1 from notes")).fetchone() is None

    # The goals of the agent count as they were when it was asked for.
    goals = Goals(queue.pool)
    goal = await goals.add(ANN, "Is a bad one", ["notes"])
    given = {"a": Case(message="hi")}
    id = await practice.start(ANN, agent, given, CAST)
    await goals.change(ANN, goal, "Is brief")
    assert await runner.run_next()
    [result] = await Scores(queue.pool).results(id)
    assert result.verdicts == [["Is a bad one", False, "it is bad"]]
    assert (await Scores(queue.pool).run(id)).goals[0]["text"] == "Is a bad one"

    id = await practice.start(ANN, agent, given, CAST)
    await agents.remove(run_id, "notes")
    assert await runner.run_next()
    assert "was removed" in (await Scores(queue.pool).run(id)).problem


async def test_who_may_run_tests_and_how_many(queue, settings, ask):
    practice, _, _ = ask
    off = Practice(
        queue.pool, settings.model_copy(update={"max_eval_usd": Decimal(0)}), practice.models
    )
    with pytest.raises(Refused, match="turned off"):
        await off.start(ANN, None, ONE, CAST)
    with pytest.raises(Refused, match="no test"):
        await practice.start(ANN, None, {}, CAST)
    plan = Cast("scripted", "claude_plan:claude-opus-5-6", "scripted")
    with pytest.raises(Refused, match="own Claude plan"):
        await practice.start(ANN, None, ONE, plan)
    ids = [await practice.start(ANN, None, ONE, CAST) for _ in range(3)]
    with pytest.raises(Refused, match="not over yet"):
        await practice.start(ANN, None, ONE, CAST)
    await practice.stop(ids[0])
    assert (await Scores(queue.pool).run(ids[0])).status == "stopped"
    await sql(queue, "update eval_runs set cost_usd = 60, status = 'done'")
    with pytest.raises(Refused, match="used up"):
        await practice.start(ANN, None, ONE, CAST)
    await practice.start(BOB, None, ONE, CAST)


async def test_a_run_that_is_stopped_or_cut_off(queue, settings, ask):
    practice, runner, _ = ask

    class Slow(ScriptedModel):
        async def _agenerate(self, *args, **kwargs):
            await asyncio.sleep(60)

    models = Models(practice.settings, lambda _: Slow())
    slow = Runner(queue.pool, practice.settings, models)
    id = await practice.start(ANN, None, ONE, CAST)
    work = asyncio.create_task(slow.run_next())
    scores = Scores(queue.pool)
    async with asyncio.timeout(30):
        while (await scores.run(id)).status != "running":
            await asyncio.sleep(0.1)
        await practice.stop(id)
        assert await work
    assert (await scores.run(id)).status == "stopped"

    # The worker that had it is gone.
    id = await practice.start(ANN, None, ONE, CAST)
    await sql(queue, "update eval_runs set status = 'running' where id = %s", id)
    assert not await runner.run_next()
    assert "restarted" in (await scores.run(id)).problem


def test_the_judge_is_another_model(settings):
    prices = {
        f"a:{name}": PRICE.model_copy(update={"output": cost})
        for name, cost in (("small", 1), ("middle", 5), ("large", 20))
    }
    models = Models(settings.model_copy(update={"prices": {**prices, "b:other": PRICE}}))
    practice = Practice(None, settings, models)
    usable = [*prices, "b:other"]
    assert practice.judge_for("a:small", usable) == "a:middle"
    assert practice.judge_for("a:large", usable) == "a:middle"
    assert practice.judge_for("b:other", usable) == "b:other"
