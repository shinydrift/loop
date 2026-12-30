"""Spending limits and models that admins set by asking loop, or with a few fixed words."""

import asyncio
from decimal import Decimal

import pytest
import pytest_asyncio
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from scripted import PRICE, ScriptedModel
from test_asking import Teller
from test_custom import JOB, ask, for_email, sql
from test_guard import put_off
from test_slack import slack  # noqa: F401
from test_worker import finish, serving

from loop_server.agent import build_agent
from loop_server.agents import CustomBuilder, build_agents
from loop_server.config import Settings
from loop_server.custom import CustomAgents
from loop_server.models import Models, make_model
from loop_server.tuning import Tuning
from loop_server.worker import Worker

ADA, ALICE, BOB = "ada@acme.test", "alice@acme.test", "bob@acme.test"
CHEAP, PLAN = "other:cheap", "claude_plan:claude-opus-5-6"


@pytest.fixture
def settings(settings):
    prices = {**settings.prices, CHEAP: PRICE.model_copy(update={"output": Decimal("0.25")})}
    limits = {"max_day_usd": Decimal(500), "max_person_day_usd": Decimal(500)}
    return settings.model_copy(update={"prices": prices, **limits})


@pytest_asyncio.fixture
async def agents(queue):
    agents = CustomAgents(queue.pool)
    await agents.roles.give(ADA, "admin", "test")
    await agents.roles.give(ALICE, "builder", "test")
    return agents


@pytest.fixture
def tuning(queue):
    return Tuning(queue.pool)


@pytest.fixture
def cheap():
    return Teller(seen=[], offered=[])


@pytest.fixture
def models(settings, cheap):
    def make(settings):
        if settings.model != CHEAP:
            raise ValueError("It has no key.")
        return cheap

    return Models(settings, make)


@pytest.fixture
def make_worker(queue, settings, models):
    def make(model=None):
        model = model or ScriptedModel()

        def build(model):
            return build_agents(model, queue, models=models)

        built, custom = build(model), CustomBuilder(model, queue)

        async def itself(chosen):
            return build(chosen or model)["assistant"]

        return Worker(
            queue,
            built["assistant"],
            settings,
            built,
            custom.build,
            models,
            itself,
        )

    return make


@pytest.fixture
def do(queue, make_worker):
    """Has loop call a tool for a person who approves. Returns what they saw and the result."""

    async def do(asker, tool, meanwhile=None, **args):
        async with serving(make_worker(Teller(steps=[tool], args=args, seen=[]))):
            run = await queue.enqueue("do it", requested_by=asker)
            async with asyncio.timeout(15):
                while (now := await queue.get(run.id)).status in ("queued", "running"):
                    await asyncio.sleep(0.02)
            shown = None
            if now.status == "waiting":
                [action] = await queue.list_actions(run.id)
                shown = action.preview["text"]
                if meanwhile:
                    await meanwhile()
                await queue.decide(run.id, action.id, True, decided_by=asker)
                [now] = await finish(queue, run)
        return shown, now.output

    return do


async def cost(queue, run):
    return (await queue.spent(run.id))[0]


async def test_an_admin_changes_the_limits(queue, agents, tuning, do):
    _, refused = await do(ALICE, "change_limits", day=20)
    assert "Only an admin" in refused
    shown, done = await do(ADA, "change_limits", run=3, person=900)
    assert "For one run: $50 → $3" in shown and "everything in a day" not in shown
    assert "one person in a day is higher than the one for the whole day" in shown
    assert "Changed" in done
    await do(ADA, "change_limits", day=1000.5)
    assert await queue.limits() == {
        "max_run_usd": 3,
        "max_person_day_usd": 900,
        "max_day_usd": Decimal("1000.5"),
    }
    _, all_of_it = await do(BOB, "show_settings")
    assert "run: $3 " in all_of_it and "day: $1000.50" in all_of_it
    assert "strangers: $50" in all_of_it

    async def meanwhile():
        await tuning.set_limits({"max_run_usd": Decimal(4)}, ADA)

    _, result = await do(ADA, "change_limits", meanwhile=meanwhile, run=9)
    assert "changed since" in result and (await queue.limits())["max_run_usd"] == 4
    shown, _ = await do(ADA, "change_limits", reset=True)
    assert "$4 → $50" in shown and await queue.limits() == {}


@pytest.mark.parametrize("args", [{}, {"day": -1}, {"day": 1e9}, {"run": 0.001}])
async def test_limits_that_are_refused(queue, agents, do, args):
    shown, result = await do(ADA, "change_limits", **args)
    assert shown is None and "Not done" in result


async def test_a_new_limit_counts_at_once(queue, agents, tuning, make_worker):
    await tuning.set_limits({"max_day_usd": Decimal("0.5")}, ADA)
    first = await queue.enqueue("a")
    async with serving(make_worker()):
        await finish(queue, first)
        second = await queue.enqueue("b")
        await put_off(queue, second)
        # Without a restart, what waited goes on.
        await tuning.set_limits({"max_day_usd": Decimal(5)}, ADA)
        [second] = await finish(queue, second)
    assert second.status == "succeeded"


async def test_limits_can_be_raised_when_loop_cannot_answer(
    queue,
    agents,
    slack,  # noqa: F811
):
    await agents.roles.give(ALICE, "admin", "test")
    said = []
    for text in ("limits", "Limit day $20", "limit day 99999999", "limits", "limits reset"):
        await slack.event("UALICE", text, "D1")
        said = await slack.said("D1", len(said) + 1)
    assert "none" in said[0] and "day: $20" in said[1] and "at most $10,000" in said[2]
    assert "day: $20 " in said[3] and "none" in said[4]
    # For anyone else, these are words like any others.
    await slack.event("UBOB", "limit day 20", "D2")
    [run] = await (await sql(queue, "select message from runs")).fetchall()
    assert "limit day 20" in run["message"] and await queue.limits() == {}


async def test_an_agent_gets_its_own_model(queue, agents, make_worker, models, cheap, do):
    made = await agents.save(await ask(queue, ALICE), JOB)
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")
    name = made.name
    assert "Only an admin" in (await do(ALICE, "choose_model", agent=name, model=CHEAP))[1]
    _, refused = await do(ADA, "choose_model", agent=name, model="openai:gpt-6-luna")
    assert "has no key" in refused and f"There are: {CHEAP}" in refused
    _, refused = await do(ADA, "choose_model", agent="nobody", model=CHEAP)
    assert "no agent with that name" in refused
    shown, _ = await do(ADA, "choose_model", agent=name, model=CHEAP)
    assert f"Model of {name}: scripted → {CHEAP}" in shown and "$0.25" in shown
    assert "goes to other" in shown

    async def say(agent):
        async with serving(make_worker()):
            [run] = await finish(queue, await queue.enqueue("hi", agent=agent, requested_by=ALICE))
        assert run.status == "succeeded", run.error
        return await cost(queue, run)

    # It counts for the version there is, for later ones, and at its own price.
    assert await say(made.key) == Decimal("0.25") and len(cheap.seen) == 1
    changed = await agents.save(await ask(queue, ALICE), {**JOB, "instructions": "Rhyme."})
    await sql(
        queue, "update runs set status = 'stopped', finished_at = now() where finished_at is null"
    )
    assert await say(changed.key) == Decimal("0.25")
    assert await say("assistant") == 1
    assert f"{name}: {CHEAP}" in (await do(BOB, "show_settings"))[1]

    # If its key is gone, it goes on with the usual one.
    models.make, models.made = make_model, {}
    assert await say(changed.key) == 1
    assert "cannot be used, so it has scripted" in (await do(BOB, "show_settings"))[1]
    shown, _ = await do(ADA, "choose_model", agent=name)
    assert f"{CHEAP} → scripted" in shown


async def test_loop_itself_gets_another_model_and_goes_back(
    queue,
    agents,
    make_worker,
    cheap,
    do,
    slack,  # noqa: F811
):
    shown, _ = await do(ADA, "choose_model", agent="loop", model=CHEAP)
    assert "loop itself, for everyone" in shown
    async with serving(make_worker()):
        [run] = await finish(queue, await queue.enqueue("hi", requested_by=ALICE))
        assert await cost(queue, run) == Decimal("0.25") and "save_agent" in cheap.offered
        # Without asking it, should that model not work.
        await agents.roles.give(ALICE, "admin", "test")
        await slack.event("UALICE", "model reset", "D1")
        await slack.said("D1")
        [run] = await finish(queue, await queue.enqueue("hi", requested_by=ALICE))
    assert await cost(queue, run) == 1


async def test_only_admins_who_see_an_email_agent_choose_its_model(queue, agents, do):
    await for_email(queue, BOB)
    _, refused = await do(ADA, "choose_model", agent="email", model=CHEAP)
    assert "no agent with that name" in refused


def test_only_models_with_a_key_can_be_chosen(monkeypatch, database_url):
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    plan = {"claude_person": ALICE, "claude_relay_key": "k" * 16}
    models = Models(Settings(database_url=database_url, model=PLAN, _env_file=None, **plan))
    usable = models.usable()
    assert usable[0] == PLAN and "openai:gpt-6-luna" in usable
    assert not [name for name in usable if name.startswith(("anthropic:", "google"))]
    assert "ANTHROPIC_API_KEY" in models.problem("anthropic:claude-opus-5-6")
    assert "No price" in models.problem("openai:unknown")


async def test_a_plan_still_serves_only_its_person(queue, settings, agents, tuning, cheap):
    settings = settings.model_copy(update={"claude_person": ALICE})
    models = Models(settings, lambda _: cheap)
    await tuning.set_model(None, PLAN, ADA)
    usual = build_agent(ScriptedModel(), AsyncPostgresSaver(queue.pool), queue, [])

    async def make_itself(_):
        return build_agent(cheap, AsyncPostgresSaver(queue.pool), queue, [])

    worker = Worker(queue, usual, settings, None, None, models, make_itself)
    async with serving(worker):
        [mine] = await finish(queue, await queue.enqueue("hi", requested_by=ALICE))
        [other] = await finish(queue, await queue.enqueue("hi", requested_by=BOB))
    assert mine.status == "succeeded" and "NotTheirPlan" in other.error
