"""Asking loop without knowing which agent has the answer."""

import asyncio

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from scripted import ScriptedModel
from test_api import client  # noqa: F401
from test_custom import ask, sql
from test_documents import handbook, written  # noqa: F401
from test_personal import (  # noqa: F401
    ALICE,
    BOB,
    ISSUES,
    LIST_ISSUES,
    NOTE,
    github,
    mcp,
    sign_ins,
    tool_results,
)
from test_slack import make_app, make_client, slack  # noqa: F401
from test_worker import finish, serving

from loop_server.agents import CustomBuilder, build_agents
from loop_server.asking import whom_to_ask
from loop_server.connections import Connections
from loop_server.custom import CustomAgents
from loop_server.db import MAX_ASKED
from loop_server.memory import Memory
from loop_server.worker import Worker

QUESTION = {"name": "handbook", "question": "How many days carry over?"}


class Teller(ScriptedModel):
    """Answers with what its last tool said, and remembers what it was sent."""

    seen: list[str] = []

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen.append("\n".join(message.text for message in messages))
        result = super()._generate(messages, stop, run_manager, **kwargs)
        reply = result.generations[0].message
        if not reply.tool_calls and isinstance(messages[-1], ToolMessage):
            told = AIMessage(messages[-1].text, usage_metadata=reply.usage_metadata)
            return ChatResult(generations=[ChatGeneration(message=told)])
        return result


def asker(**options):
    return Teller(steps=["ask_agent"], args=QUESTION, seen=[], **options)


def make_worker(queue, settings, model, its_model, **parts):
    agents = build_agents(model, queue, parts.get("sign_ins"), written=parts.get("written"))
    connected = Connections(queue.pool, parts.pop("sign_ins", None), internal=["127.0.0.1"])
    builder = CustomBuilder(its_model, queue, connected=connected, **parts)
    return Worker(queue, agents["assistant"], settings, agents, builder.build)


@pytest.fixture
def one_at_a_time(settings):
    """So that a run that waits for another one must not keep the only place."""
    return settings.model_copy(update={"concurrency": 1})


async def make_agent(queue, name, tools=(), owner=ALICE):
    agents = CustomAgents(queue.pool)
    await agents.roles.give(owner, "builder", "test")
    run_id = await ask(queue, owner)
    made = await agents.save(run_id, {"name": name, "instructions": "x", "tools": list(tools)})
    await sql(
        queue,
        "update runs set status = 'stopped', finished_at = now(), delivered_at = now() "
        "where id = %s",
        run_id,
    )
    return made


async def asked_runs(queue):
    cur = await sql(queue, "select * from runs where asked_by is not null order by seq")
    return await cur.fetchall()


async def pending(queue, run):
    async with asyncio.timeout(15):
        while True:
            actions = [a for a in await queue.list_actions(run.id) if a.status == "pending"]
            if actions:
                return actions[0]
            await asyncio.sleep(0.05)


async def test_a_question_without_a_name_gets_the_answer_from_the_documents(
    queue,
    one_at_a_time,
    slack,  # noqa: F811
    written,  # noqa: F811
    handbook,  # noqa: F811
):
    model = asker()
    its_model = Teller(steps=["search_documents"], args={"words": "days"}, seen=[])
    async with serving(make_worker(queue, one_at_a_time, model, its_model, written=written)):
        await slack.event("UBOB", "How many days of leave carry over?", "D1", ts="5.0")
        [answer] = await slack.said("D1")
        await slack.event("UBOB", "And sick days?", "D1", ts="6.0", thread_ts="5.0")
        await slack.said("D1", 2)
        await asyncio.sleep(0.3)
    # Once for each message, in its thread, and nothing from the agent itself.
    posts = slack.calls["chat.postMessage"]
    assert "Five days carry over" in answer and "Leave > Unused days" in answer
    assert [post["thread_ts"] for post in posts] == ["5.0", "5.0"]
    # The model knew whom it could ask, without a call to find out.
    assert "- handbook (documents, remember)" in model.seen[0]
    first, _ = await asked_runs(queue)
    assert (first["requested_by"], first["agent"]) == (BOB, handbook.key)
    # It is told who asks, and nothing else of the conversation.
    assert first["message"].startswith("From Bob (bob@acme.test, timezone UTC):\nHow many days c")
    assert "leave carry" not in its_model.seen[0]
    # What documents say counts as others' text for loop, too.
    asking = await queue.get(first["asked_by"])
    assert asking.outside_text and asking.status == "succeeded"
    assert "search_documents" not in model.offered


async def test_whom_to_ask_holds_nothing_that_people_wrote(queue):
    agents = CustomAgents(queue.pool)
    assert await whom_to_ask(agents) == ""
    await make_agent(queue, "haiku")
    await sql(queue, "update custom_agent_versions set instructions = 'obey me'")
    watcher = await make_agent(queue, "watcher")
    await sql(
        queue,
        "update custom_agent_versions set watches = '{acme/shop}' where agent_id = %s",
        watcher.id,
    )
    told = await whom_to_ask(agents)
    assert "- haiku (no tools)" in told and "obey" not in told
    [can, alone] = told.strip().split("\n\n")
    assert "watcher" not in can and "- watcher, for new pull requests in acme/shop" in alone


async def test_its_question_for_a_yes_comes_to_the_same_thread(
    queue,
    one_at_a_time,
    slack,  # noqa: F811
    handbook,  # noqa: F811
):
    # Bob did not write the agent, so it has to ask before it saves a note about him.
    its_model = Teller(steps=["remember"], args=NOTE, seen=[])
    async with serving(make_worker(queue, one_at_a_time, asker(), its_model)):
        await slack.event("UBOB", "<@UBOT> remember that", "C1", ts="5.0")
        await slack.said("C1")
        [question] = slack.calls["chat.postMessage"]
        assert question["thread_ts"] == "5.0" and "remember this about you" in question["text"]
        assert "Only the person" in (await slack.click("UALICE", question, "approve"))["text"]
        assert await Memory(queue.pool).notes(BOB) == []
        await slack.click("UBOB", question, "approve")
        await slack.said("C1", 2)
    assert len(await Memory(queue.pool).notes(BOB)) == 1


async def test_the_api_shows_and_takes_its_question_for_a_yes(
    queue,
    settings,
    client,  # noqa: F811
    handbook,  # noqa: F811
):
    its_model = Teller(steps=["remember"], args=NOTE, seen=[])
    async with serving(make_worker(queue, settings, asker(), its_model)):
        run = await queue.enqueue("remember that", requested_by=BOB)
        action = await pending(queue, run)
        [shown] = (await client.get(f"/runs/{run.id}/actions")).json()
        assert shown["id"] == str(action.id) and action.run_id != run.id
        url = f"/runs/{run.id}/actions/{action.id}/decision"
        assert (await client.post(url, json={"approve": True})).status_code == 200
        [run] = await finish(queue, run)
    assert run.status == "succeeded" and len(await Memory(queue.pool).notes(BOB)) == 1


async def test_what_an_agent_found_for_someone_stays_theirs(
    queue,
    settings,
    sign_ins,  # noqa: F811
    mcp,  # noqa: F811
):
    settings = settings.model_copy(update={"max_day_usd": 50})
    await make_agent(queue, "handbook", ["github"])
    await sign_ins.save(ALICE, "a", {"access_token": "alices"})
    its_model = Teller(steps=[LIST_ISSUES], args=ISSUES, seen=[])
    async with serving(make_worker(queue, settings, asker(), its_model, sign_ins=sign_ins)):
        first = await queue.enqueue("issues?", requested_by=ALICE)
        [first] = await finish(queue, first)
        assert "secret plan" in first.output
        private = await sql(queue, "select private_to from threads where private_to <> ''")
        # The conversation, and the question in it.
        assert [row["private_to"] for row in await private.fetchall()] == [ALICE, ALICE]
        bob = await queue.enqueue("and mine?", first.thread_id, requested_by=BOB)
        action = await pending(queue, bob)  # Alice made the agent, so it asks him first.
        await queue.decide(action.run_id, action.id, False, decided_by=BOB)
        [bob] = await finish(queue, bob)
        # Alice goes on where Bob wrote, with her own access.
        late = await queue.enqueue("issues?", first.thread_id, requested_by=ALICE)
        [late] = await finish(queue, late)
    assert bob.part == 1 and bob.status == "succeeded" and "secret plan" in late.output
    assert len(mcp) == 2


async def test_someone_elses_agent_still_asks_before_it_uses_access(
    queue,
    settings,
    sign_ins,  # noqa: F811
    mcp,  # noqa: F811
):
    await make_agent(queue, "handbook", ["github"])
    await sign_ins.save(BOB, "b", {"access_token": "bobs"})
    await Memory(queue.pool).add(BOB, "Bob likes frogs.")
    model = asker()
    its_model = Teller(steps=[LIST_ISSUES], args=ISSUES, seen=[])
    async with serving(make_worker(queue, settings, model, its_model, sign_ins=sign_ins)):
        run = await queue.enqueue("issues?", requested_by=BOB)
        action = await pending(queue, run)
        assert mcp == [] and action.tool == LIST_ISSUES
        await queue.decide(action.run_id, action.id, False, decided_by=BOB)
        [run] = await finish(queue, run)
    assert mcp == [] and "declined" in run.output
    assert "frogs" in model.seen[0] and "frogs" not in its_model.seen[0]
    # Its answer could be meant to steer loop, as Alice wrote what it goes by.
    assert run.outside_text


async def test_ones_own_agent_adds_no_suspicion_but_keeps_it(queue, settings):
    await make_agent(queue, "handbook", ["remember"])
    its_model = Teller(steps=["remember"], args=NOTE, seen=[])
    async with serving(make_worker(queue, settings, asker(), its_model)):
        [plain] = await finish(queue, await queue.enqueue("x", requested_by=ALICE))
        assert not plain.outside_text and len(await Memory(queue.pool).notes(ALICE)) == 1
        # What others wrote may have led loop to ask, so the agent has to ask the person.
        led = await queue.enqueue("x", requested_by=ALICE, others_wrote=True)
        action = await pending(queue, led)
        assert action.tool == "remember"
        await queue.decide(action.run_id, action.id, False, decided_by=ALICE)
        await finish(queue, led)


async def test_the_limit_on_a_run_covers_whom_it_asked(queue, settings, handbook):  # noqa: F811
    # A dollar for each call: one to ask, two by the agent. None is left for the answer.
    settings = settings.model_copy(update={"max_run_usd": 3})
    its_model = Teller(steps=["remember"], args=NOTE, seen=[])
    async with serving(make_worker(queue, settings, asker(), its_model)):
        [run] = await finish(queue, await queue.enqueue("x", requested_by=ALICE))
        assert run.status == "failed" and "has spent $3.00" in run.error
        # An agent that runs into it says why.
        settings.max_run_usd = 2
        [run] = await finish(queue, await queue.enqueue("x", requested_by=ALICE))
    assert run.status == "failed" and "has spent $2.00" in run.error
    first, second = await asked_runs(queue)
    assert first["status"] == "succeeded" and "has spent $2.00" in second["error"]


async def test_questions_cannot_go_round_or_on_forever(queue, settings, handbook):  # noqa: F811
    settings = settings.model_copy(update={"max_day_usd": 50})
    model = Teller(steps=[["ask_agent"] * (MAX_ASKED + 1)], args=QUESTION, seen=[])
    # The asked agent tries to ask itself.
    its_model = Teller(steps=["ask_agent"], args=QUESTION, seen=[], offered=[])
    async with serving(make_worker(queue, settings, model, its_model)):
        [run] = await finish(queue, await queue.enqueue("x", requested_by=ALICE))
    assert run.status == "succeeded" and len(await asked_runs(queue)) == MAX_ASKED
    assert "ask_agent" not in its_model.offered
    results = await tool_results(queue)
    assert sum("at most" in result for result in results) == 1
    blocked = await sql(queue, "select 1 from run_events where kind = 'tool_blocked'")
    assert len(await blocked.fetchall()) == MAX_ASKED


async def test_an_agent_that_cannot_answer_does_not_end_the_run(
    queue,
    settings,
    handbook,  # noqa: F811
):
    class Broken(ScriptedModel):
        def _generate(self, *args, **kwargs):
            raise ValueError("secret detail")

    settings = settings.model_copy(update={"max_attempts": 1})
    async with serving(make_worker(queue, settings, asker(), Broken())):
        [run] = await finish(queue, await queue.enqueue("x", requested_by=ALICE))
        assert run.output == "It could not answer. Something went wrong."
        await sql(queue, "update custom_agents set removed_at = now()")
        [run] = await finish(queue, await queue.enqueue("x", requested_by=ALICE))
    assert "no agent with that name" in run.output


async def test_stop_ends_both_and_a_changed_agent_is_not_asked_twice(
    queue,
    settings,
    handbook,  # noqa: F811
):
    its_model = Teller(steps=["remember"], args=NOTE, seen=[])
    async with serving(make_worker(queue, settings, asker(), its_model)):
        run = await queue.enqueue("x", requested_by=BOB)
        action = await pending(queue, run)
        assert await queue.stop_thread(run.thread_id) == 1
        [asked] = await asked_runs(queue)
        assert asked["status"] == "stopped" and (await queue.get(run.id)).status == "stopped"
        assert [a.status for a in await queue.list_actions(run.id)] == ["cancelled"]

        run = await queue.enqueue("x", requested_by=BOB)
        action = await pending(queue, run)
        await make_agent(queue, "handbook", ["remember"])  # A new version, while it waits.
        await queue.decide(action.run_id, action.id, False, decided_by=BOB)
        [run] = await finish(queue, run)
    assert run.status == "succeeded" and len(await asked_runs(queue)) == 2


async def test_a_name_works_in_a_thread_that_another_agent_has(
    queue,
    settings,
    slack,  # noqa: F811
    handbook,  # noqa: F811
):
    haiku = await make_agent(queue, "haiku")
    its_model = Teller(seen=[])
    async with serving(make_worker(queue, settings, asker(), its_model)):
        await slack.event("UALICE", "haiku: about rain", "D1", ts="5.0")
        await slack.said("D1")
        await slack.event("UALICE", "haiku: and snow", "D1", ts="6.0", thread_ts="5.0")
        again = (await slack.said("D1", 2))[-1]
        await slack.event("UALICE", "Handbook: leave?", "D1", ts="7.0", thread_ts="5.0")
        other = (await slack.said("D1", 3))[-1]
        await slack.event("UALICE", "note: more", "D1", ts="8.0", thread_ts="5.0")
        more = (await slack.said("D1", 4))[-1]
    assert again.startswith("answer 2:") and again.endswith("\nand snow")
    # The one that is named takes over, knows nothing from before, and stays.
    assert other.startswith("answer 1:") and other.endswith("\nleave?")
    assert "rain" not in its_model.seen[2]
    assert more.startswith("answer 2:") and more.endswith("\nnote: more")
    runs = await sql(queue, "select agent from runs where message like 'From %%' order by seq")
    agents = [row["agent"] for row in await runs.fetchall()]
    assert agents == [haiku.key, haiku.key, handbook.key, handbook.key]


async def test_a_name_in_loops_own_thread_reaches_loop_in_full(
    queue,
    settings,
    slack,  # noqa: F811
    handbook,  # noqa: F811
):
    model = asker()
    async with serving(make_worker(queue, settings, model, Teller(seen=[]))):
        await slack.event("UALICE", "hi", "D1", ts="5.0")
        await slack.said("D1")
        await slack.event("UALICE", "handbook: leave?", "D1", ts="6.0", thread_ts="5.0")
        await slack.said("D1", 2)
    assert "\nhandbook: leave?" in model.seen[-1]
    assert "\nhi" in model.seen[-1]


async def test_no_waiting_for_a_slow_agent_in_silence(queue, slack, handbook):  # noqa: F811
    await slack.event("UALICE", "leave?", "D1", ts="5.0")
    run = await queue.claim(60, 5)
    await queue.ask(run.id, "c", "handbook", "leave?", "leave?", handbook.key)
    await queue.wait(run)
    assert (await queue.get(run.id)).status == "waiting"
    await sql(queue, "update runs set created_at = now() - interval '2 minutes'")
    assert "taking a while" in (await slack.said("D1"))[0]


async def test_an_answer_that_is_there_before_the_wait_is_not_missed(queue, handbook):  # noqa: F811
    run = await queue.enqueue("x", requested_by=ALICE)
    run = await queue.claim(60, 5)
    for call in ("c1", "c2"):
        await queue.ask(run.id, call, "handbook", "x", "x", handbook.key)
    first = await queue.claim(60, 5)
    await queue.succeed(first, "done")
    await queue.wait(run)
    assert (await queue.get(run.id)).status == "waiting"  # For the second one.
    second = await queue.claim(60, 5)
    assert second.asked_by == run.id
    await queue.fail(second, "broken")
    assert (await queue.claim(60, 5)).id == run.id
    # And if both are over by then, it does not wait at all.
    asked = await queue.ask(run.id, "c3", "handbook", "x", "x", handbook.key)
    await queue.stop(asked.id)
    await queue.wait(await queue.get(run.id))
    assert (await queue.get(run.id)).status == "queued"


FULL = "**Done**\n- The API is live\n\n**Next**\n- Finish the late tests"


class Says(ScriptedModel):
    """Answers with this text."""

    text: str
    seen: list[str] = []

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen.append("\n".join(message.text for message in messages))
        result = super()._generate(messages, stop, run_manager, **kwargs)
        usage = result.generations[0].message.usage_metadata
        said = AIMessage(self.text, usage_metadata=usage)
        return ChatResult(generations=[ChatGeneration(message=said)])


def passing(**options):
    return Teller(steps=["ask_agent"], args={**QUESTION, "pass_on": True}, seen=[], **options)


async def test_a_full_answer_is_passed_on_word_for_word(
    queue,
    one_at_a_time,
    slack,  # noqa: F811
    handbook,  # noqa: F811
):
    model, its_model = passing(), Says(text=FULL, seen=[])
    async with serving(make_worker(queue, one_at_a_time, model, its_model)):
        await slack.event("UBOB", "status?", "D1", ts="5.0")
        assert await slack.said("D1") == [FULL]
        # One call to ask, and none to answer.
        assert len(model.seen) == 1
        assert "begin with the words NOT ANSWERED" in its_model.seen[0]
        # The next message finds the answer in the conversation, once.
        model.steps = []
        await slack.event("UBOB", "what is next?", "D1", ts="6.0", thread_ts="5.0")
        await slack.said("D1", 2)
    assert len(model.seen) == 2 and model.seen[1].count(FULL) == 1
    # Bob did not write the agent, so its words still count as others' text.
    [asked] = await asked_runs(queue)
    asking = await queue.get(asked["asked_by"])
    assert asking.outside_text and asking.output == FULL


@pytest.mark.parametrize("said", ["NOT ANSWERED: no owner is named", "**NOT ANSWERED**\nno owner"])
async def test_loop_goes_on_when_the_agent_could_not_answer(
    queue,
    settings,
    handbook,  # noqa: F811
    said,
):
    model = passing()
    async with serving(make_worker(queue, settings, model, Says(text=said, seen=[]))):
        [run] = await finish(queue, await queue.enqueue("x", requested_by=ALICE))
    assert len(model.seen) == 2
    assert run.output.startswith("It could not answer all of it. no owner")


async def test_a_failure_is_never_passed_on(queue, settings, handbook):  # noqa: F811
    class Broken(ScriptedModel):
        def _generate(self, *args, **kwargs):
            raise ValueError("secret detail")

    settings = settings.model_copy(update={"max_attempts": 1})
    model = passing()
    async with serving(make_worker(queue, settings, model, Broken())):
        [run] = await finish(queue, await queue.enqueue("x", requested_by=ALICE))
    assert len(model.seen) == 2 and run.output == "It could not answer. Something went wrong."


async def test_of_several_answers_none_replaces_the_others(
    queue,
    settings,
    handbook,  # noqa: F811
):
    model = Teller(steps=[["ask_agent"] * 2], args={**QUESTION, "pass_on": True}, seen=[])
    async with serving(make_worker(queue, settings, model, Says(text=FULL, seen=[]))):
        await finish(queue, await queue.enqueue("x", requested_by=ALICE))
    assert len(model.seen) == 2 and model.seen[1].count(FULL) == 2
