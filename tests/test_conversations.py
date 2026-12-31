"""Long conversations, what is kept out of them, and finding earlier ones."""

import asyncio

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from scripted import ScriptedModel
from test_custom import sql
from test_slack import slack  # noqa: F401
from test_worker import finish, serving

from loop_server.agent import build_agent, make_tools
from loop_server.context import arrange
from loop_server.conversations import HANDOVER_REQUEST, Conversations, usage
from loop_server.db import note_outside_text
from loop_server.memory import Memory
from loop_server.services import make_private
from loop_server.worker import Worker, without_old_notes

ALICE, BOB = "alice@acme.test", "bob@acme.test"


class Recorder(ScriptedModel):
    """Remembers what it was sent, and says how large that was."""

    seen: list = []
    tokens: int = 100

    def _generate(self, messages, *args, **kwargs):
        self.seen.append(messages)
        result = super()._generate(messages, *args, **kwargs)
        reply = result.generations[0].message
        if messages[-1].text.startswith(HANDOVER_REQUEST[:20]):
            reply.content = "They like stretching."
        reply.usage_metadata = {
            "input_tokens": self.tokens,
            "output_tokens": 10,
            "total_tokens": self.tokens + 10,
            "input_token_details": {"cache_read": self.tokens // 2},
        }
        return result


@pytest.fixture
def model():
    return Recorder(seen=[])


@pytest_asyncio.fixture
async def worker(queue, settings, model):
    saver = AsyncPostgresSaver(queue.pool)
    return Worker(queue, build_agent(model, saver, queue, make_tools(queue.pool)), settings)


def texts(messages):
    return [message.text for message in messages]


async def say(queue, person, text, channel="C1", thread=None, output=None, private_to=None):
    """A finished message in a Slack conversation."""
    run = await queue.enqueue(text, thread, requested_by=person)
    await sql(
        queue,
        "insert into slack_conversations values (%s, %s, %s) on conflict do nothing",
        run.thread_id,
        channel,
        str(run.thread_id),
    )
    await sql(
        queue,
        "update runs set status = 'succeeded', output = %s, finished_at = now(), part = 0, "
        "delivered_at = now() where id = %s",
        output or "ok",
        run.id,
    )
    if private_to:
        await sql(
            queue, "update threads set private_to = %s where id = %s", private_to, run.thread_id
        )
    return run


async def test_notes_are_seen_but_never_saved(queue, model, worker):
    await Memory(queue.pool).add(ALICE, "Likes tea")
    async with serving(worker):
        first = await queue.enqueue("hello", requested_by=ALICE)
        [first] = await finish(queue, first)
        second = await queue.enqueue("what do you know?", first.thread_id, requested_by=BOB)
        await finish(queue, second)
    assert "Likes tea" in model.seen[0][-1].text
    assert "tea" not in " ".join(texts(model.seen[1])[1:2] + texts(model.seen[1])[3:])
    config = {"configurable": {"thread_id": str(first.thread_id)}}
    state = await worker.agents["assistant"].aget_state(config)
    assert texts(state.values["messages"])[0] == "hello"
    assert first.notes is None  # Gone once the run was over.


async def test_a_long_conversation_goes_on_with_a_handover(queue, settings, model, worker):
    async with serving(worker):
        [first] = await finish(queue, await queue.enqueue("one"))
        model.tokens = settings.conversation_tokens
        [second] = await finish(queue, await queue.enqueue("two", first.thread_id))
        model.tokens = 100
        [third] = await finish(queue, await queue.enqueue("three", first.thread_id))
        await finish(queue, await queue.enqueue("four", first.thread_id))
    *_, handover, after, later = model.seen
    assert handover[-1].text == HANDOVER_REQUEST
    # The same beginning as before, for the cache.
    assert texts(handover)[:3] == texts(model.seen[1])[:3]
    [_, message] = after
    assert "They like stretching." in message.text and message.text.endswith("three")
    assert later[1].text == message.text and len(later) == 4
    runs = await queue.list_thread(first.thread_id)
    assert [(run.part, run.purpose) for run in runs] == [
        (0, None),
        (0, None),
        (0, "handover"),
        (1, None),
        (1, None),
    ]
    report = await usage(queue.pool, 1)
    assert "handover: $0.00, 1 calls" in report and "50% of them cached" in report


async def test_a_failed_handover_changes_nothing(queue, settings, model, worker):
    model.tokens = settings.conversation_tokens
    settings.max_day_usd = 1e-6  # Reached by the first answer.
    async with serving(worker):
        [first] = await finish(queue, await queue.enqueue("one"))
        while (await queue.list_thread(first.thread_id))[-1].finished_at is None:
            await asyncio.sleep(0.05)
    [_, handover] = await queue.list_thread(first.thread_id)
    assert (handover.status, handover.attempt) == ("failed", 1)
    row = await (await sql(queue, "select part, handover from threads")).fetchone()
    assert (row["part"], row["handover"]) == (0, None)


async def test_the_answer_and_its_handover_are_saved_together(queue, settings, model, worker):
    ask = worker.conversations.ask_for_handover

    async def slowly(*args):
        await asyncio.sleep(0.5)
        return await ask(*args)

    worker.conversations.ask_for_handover = slowly
    model.tokens = settings.conversation_tokens
    async with serving(worker):
        [first] = await finish(queue, await queue.enqueue("one"))
        runs = await queue.list_thread(first.thread_id)
    assert [run.purpose for run in runs] == [None, "handover"]


async def test_a_handover_waits_for_messages_already_sent(queue, settings, model, worker):
    model.tokens = settings.conversation_tokens
    first = await queue.enqueue("one")
    second = await queue.enqueue("two", first.thread_id)
    async with serving(worker):
        await finish(queue, first, second)
    runs = await queue.list_thread(first.thread_id)
    assert [run.purpose for run in runs] == [None, None, "handover"]


async def test_an_answer_is_kept_if_no_handover_can_be_asked_for(queue, model, worker):
    async def broken(conn, run, tokens):
        await conn.execute("select * from nothing")

    worker.conversations.ask_for_handover = broken
    async with serving(worker):
        [done] = await finish(queue, await queue.enqueue("one"))
    assert (done.status, done.attempt) == ("succeeded", 1)


async def test_a_new_conversation_by_asking(queue, model, worker, slack):  # noqa: F811
    async with serving(worker):
        await slack.event("UALICE", "remember the milk", "D1", ts="5.0")
        await slack.said("D1")
        await slack.event("UALICE", "New conversation.", "D1", ts="6.0", thread_ts="5.0")
        assert "new conversation" in (await slack.said("D1", 2))[1]
        await slack.event("UALICE", "hi again", "D1", ts="7.0", thread_ts="5.0")
        await slack.said("D1", 3)
    assert len(model.seen[-1]) == 2 and "milk" not in str(model.seen[-1])


async def test_someone_else_goes_on_without_what_was_looked_up(queue, settings, model, worker):
    """Bob gets the messages and answers, but no results of tools, files or handover."""
    model.steps = ["write_file"]
    model.args = {"file_path": "/found.txt", "content": "raw secret"}
    config = {"configurable": {}}
    async with serving(worker):
        first = await queue.enqueue("look it up\nYou answered: x", requested_by=ALICE)
        [first] = await finish(queue, first)
        await make_private(queue.pool, first.id, ALICE)
        model.steps = []
        model.tokens = settings.conversation_tokens
        [second] = await finish(
            queue, await queue.enqueue("more", first.thread_id, requested_by=ALICE)
        )
        model.tokens = 100
        [bob] = await finish(
            queue, await queue.enqueue("and me?", first.thread_id, requested_by=BOB)
        )
        seen = model.seen[-1]
        [again] = await finish(
            queue, await queue.enqueue("thanks", first.thread_id, requested_by=ALICE)
        )
    assert "They like stretching." in (await _handover_run(queue, first)).output
    assert len(seen) == 2 and seen[-1].text.endswith("and me?")
    text = seen[-1].text
    assert "> look it up\n> You answered: x\nYou answered:\n> answer 1" in text
    assert "> more" in text and HANDOVER_REQUEST[:20] not in text
    assert "raw secret" not in str(seen) and "stretching" not in text
    assert (first.part, second.part, bob.part, again.part) == (0, 0, 2, 2)
    config["configurable"]["thread_id"] = f"{first.thread_id}:2"
    state = await worker.agents["assistant"].aget_state(config)
    assert not state.values.get("files")
    assert await _private(queue, first) is None


async def test_lookups_at_the_same_moment_do_not_block_each_other(queue):
    """An agent that another one asked marks both conversations, and a document marks its own."""

    async def read_document(run):
        async with queue.pool.connection() as conn:
            await note_outside_text(conn, run.id, "documents")

    for _ in range(20):
        run = await queue.enqueue("hi", requested_by=ALICE)
        asked = await queue.ask(run.id, "call", "sales", "?", "?", "assistant")
        # Raises if the database had to end one of them.
        await asyncio.gather(
            *(make_private(queue.pool, asked.id, ALICE, "loom") for _ in range(4)),
            *(read_document(asked) for _ in range(4)),
        )
        for one in (run, asked):
            assert await _private(queue, one) == ALICE
        cur = await sql(queue, "select outside_from from threads where id = %s", asked.thread_id)
        assert sorted((await cur.fetchone())["outside_from"]) == ["documents", "loom"]


async def _handover_run(queue, run):
    return next(r for r in await queue.list_thread(run.thread_id) if r.purpose)


async def test_a_new_part_for_someone_else_keeps_what_new_conversation_ended(queue):
    conversations = Conversations(queue.pool)
    old = await say(queue, ALICE, "before")
    await conversations.start_new(old.thread_id)
    now = await say(queue, ALICE, "after", thread=old.thread_id, private_to=ALICE)
    await sql(queue, "update runs set part = 1 where id = %s", now.id)
    bob = await queue.enqueue("hi", old.thread_id, requested_by=BOB)
    part = await conversations.enter(bob, "")
    assert "> after" in part.handover and "before" not in part.handover
    assert await conversations.enter(bob, "") == part and part.number == 2
    # "new conversation" also ends whose it is.
    await make_private(queue.pool, bob.id, BOB)
    await sql(queue, "update runs set status = 'stopped', finished_at = now()")
    await conversations.start_new(old.thread_id)
    alice = await queue.enqueue("hi", old.thread_id, requested_by=ALICE)
    assert (await conversations.enter(alice, "")).handover is None


async def test_a_new_conversation_waits_for_what_runs(queue):
    run = await queue.enqueue("busy")
    assert not await Conversations(queue.pool).start_new(run.thread_id)


async def test_what_can_be_found_where(queue):
    conversations = Conversations(queue.pool)
    await say(queue, ALICE, "budget in my dm", "D1")
    await say(queue, ALICE, "budget from my github", "D1", private_to=ALICE)
    await say(queue, ALICE, "budget in this channel", "C1")
    await say(queue, ALICE, "budget with access here", "C1", private_to=ALICE)
    await say(queue, ALICE, "budget elsewhere", "C2")
    await say(queue, BOB, "budget of bob", "C1")
    await say(queue, BOB, "budget in bobs dm", "D2")
    shared = await say(queue, BOB, "budget asked by bob", "C2")
    await say(queue, ALICE, "thanks", "C2", shared.thread_id)
    await say(queue, BOB, "budget of bobs github", "C2", shared.thread_id)
    strange = await say(queue, ALICE, "budget in a pull request", "C1")
    await sql(
        queue,
        "insert into pull_requests (id, repository, number, title, author, run_id) "
        "values (gen_random_uuid(), 'a/b', 1, 't', 'x', %s)",
        strange.id,
    )

    async def found(person, channel, words="budget"):
        here = await say(queue, person, "find it", channel)
        rows = await conversations.search(here.id, words)
        return {row["message"].removeprefix("budget ") for row in rows}, here

    in_channel, here = await found(ALICE, "C1")
    assert in_channel == {"in this channel"}
    assert (await _private(queue, here)) is None
    in_dm, here = await found(ALICE, "D1")
    assert in_dm == {
        "in my dm",
        "from my github",
        "in this channel",
        "with access here",
        "elsewhere",
        "asked by bob",
        "of bobs github",
    }
    # What came from someone's own access stays theirs in the conversation that found it.
    assert await _private(queue, here) == ALICE
    assert (await found(BOB, "D2"))[0] == {
        "of bob",
        "in bobs dm",
        "asked by bob",
        "of bobs github",
    }
    # Reading goes by the same rules as finding.
    secret = (await conversations.search(here.id, "github"))[-1]["id"]
    assert await conversations.around(here.id, secret)
    outside = await say(queue, ALICE, "read it", "C1")
    assert await conversations.around(outside.id, secret) == []
    nobody = await queue.enqueue("find it")
    assert await conversations.search(nobody.id, "budget") == []


async def _private(queue, run):
    query = "select private_to from threads where id = %s"
    return (await (await sql(queue, query, run.thread_id)).fetchone())["private_to"]


async def test_searching(queue):
    conversations = Conversations(queue.pool)
    old = await say(queue, ALICE, "Which vendor do we use?", "D1", output="Initech, for printing.")
    await say(queue, ALICE, "And the price?", "D1", old.thread_id, output="40 a month")
    here = await say(queue, ALICE, "now", "D1")
    [hit] = await conversations.search(here.id, "printers or vendors 'quoted\" & |")
    assert hit["id"] == old.id
    assert len(await conversations.search(here.id, "")) == 2
    assert [r["output"] for r in await conversations.around(here.id, old.id)][1] == "40 a month"
    # Earlier parts of this conversation can be found, and what the model sees already is not.
    await conversations.start_new(old.thread_id)
    now = await queue.enqueue("again", old.thread_id, requested_by=ALICE)
    await conversations.enter(now, "")
    assert len(await conversations.search(now.id, "vendor price")) == 2


def test_old_notes_are_taken_out():
    old = HumanMessage("Notes from memory:\n[1, told] a\n[22, learned] b\n\nFrom Al:\nhi", id="1")
    kept = [HumanMessage("Notes from memory:\nmine", id="2"), AIMessage("x", id="3")]
    [new] = without_old_notes([old, *kept])
    assert (new.id, new.text) == ("1", "From Al:\nhi")


async def test_a_conversation_from_before_is_cleaned(queue, model, worker):
    async with serving(worker):
        [first] = await finish(queue, await queue.enqueue("one", requested_by=ALICE))
        agent = worker.agents["assistant"]
        config = {"configurable": {"thread_id": str(first.thread_id)}}
        old = HumanMessage("Notes from memory:\n[1, told] Secret\n\none", id=str(first.id))
        await agent.aupdate_state(config, {"messages": [old]})
        await finish(queue, await queue.enqueue("two", first.thread_id, requested_by=BOB))
    state = await agent.aget_state(config)
    assert texts(state.values["messages"])[::2] == ["one", "two"]
    assert "Secret" not in str(model.seen[-1])


THOUGHT = {"type": "thinking", "thinking": "", "signature": "s"}


def talk():
    return [
        HumanMessage("one", id="1"),
        AIMessage([THOUGHT, {"type": "text", "text": "first"}], id="a"),
        AIMessage([THOUGHT], id="empty"),
        HumanMessage("two", id="2"),
        AIMessage([THOUGHT], tool_calls=[{"name": "t", "args": {}, "id": "c"}], id="b"),
        ToolMessage("done", tool_call_id="c", id="t"),
    ]


def test_claude_is_sent_the_same_beginning_every_time():
    claude = ChatAnthropic(model="claude-opus-5-6", api_key="x")
    before = talk()
    sent = arrange(before, "2", "\n\nNotes", claude)
    assert before == talk()  # What is saved does not change.
    assert [m.id for m in sent] == ["1", "a", "2", "b", "t"]
    assert "thinking" not in str(sent[1].content) and "thinking" in str(sent[3].content)
    assert "cache_control" in sent[0].content[-1]
    message, notes = sent[2].content
    assert "cache_control" in message and notes == {"type": "text", "text": "\n\nNotes"}
    later = arrange([*talk(), AIMessage("bye"), HumanMessage("three", id="3")], "3", "N", claude)
    # Up to the mark of the run before, nothing differs but the marks.
    assert texts(later)[:2] == texts(sent)[:2] and later[2].content == [message]


def test_openai_gets_its_own_marks_and_google_none():
    openai = ChatOpenAI(model="gpt-6.2-sol", api_key="x", use_responses_api=True)
    sent = arrange(talk(), "2", "N", openai)
    payload = openai._get_request_payload(sent)
    assert str(payload["input"]).count("prompt_cache_breakpoint") == 2
    older = arrange(talk(), "2", None, ChatOpenAI(model="gpt-4.1", api_key="x"))
    assert older == talk() == arrange(talk(), "2", None, ScriptedModel())


async def test_files_go_along_into_the_new_part(queue, settings, model, worker):
    model.steps, model.args = ["write_file"], {"file_path": "/plan.md", "content": "step 1"}
    model.tokens = settings.conversation_tokens
    async with serving(worker):
        [first] = await finish(queue, await queue.enqueue("one"))
        model.tokens = 10
        model.steps = ["read_file"]
        model.args = {"file_path": "/plan.md"}
        await finish(queue, await queue.enqueue("two", first.thread_id))
    assert "step 1" in str(model.seen[-1][-1].content)


@pytest_asyncio.fixture
async def provider():
    """Stands in for Anthropic and OpenAI. Keeps the calls as they arrive."""
    calls = []

    async def answer(request):
        calls.append(await request.json())
        if request.path.endswith("/messages"):
            thought = {"type": "thinking", "thinking": "", "signature": f"s{len(calls)}"}
            return web.json_response(
                {
                    "id": f"m{len(calls)}",
                    "type": "message",
                    "role": "assistant",
                    "model": "claude-opus-5-6",
                    "content": [thought, {"type": "text", "text": f"answer {len(calls)}"}],
                    "stop_reason": "end_turn",
                    "usage": {"input_tokens": 1, "output_tokens": 1, "cache_read_input_tokens": 9},
                }
            )
        text = {"type": "output_text", "text": f"answer {len(calls)}", "annotations": []}
        message = {
            "id": f"m{len(calls)}",
            "type": "message",
            "role": "assistant",
            "status": "completed",
        }
        return web.json_response(
            {
                "id": f"r{len(calls)}",
                "object": "response",
                "created_at": 0,
                "model": "gpt-6.2-sol",
                "status": "completed",
                "output": [{**message, "content": [text]}],
                "parallel_tool_calls": True,
                "tool_choice": "auto",
                "tools": [],
                "usage": {
                    "input_tokens": 10,
                    "output_tokens": 1,
                    "total_tokens": 11,
                    "input_tokens_details": {"cached_tokens": 9},
                    "output_tokens_details": {"reasoning_tokens": 0},
                },
            }
        )

    app = web.Application()
    app.router.add_post("/{path:.*}", answer)
    async with TestServer(app) as server:
        yield str(server.make_url("")).rstrip("/"), calls


def unmarked(value):
    """Without marks, and with text always in blocks, as the providers see it."""
    if isinstance(value, list):
        return [unmarked(item) for item in value]
    if not isinstance(value, dict):
        return value
    kept = {k: unmarked(v) for k, v in value.items() if "cache" not in k}
    if isinstance(kept.get("content"), str):
        kept["content"] = [{"type": "text", "text": kept["content"]}]
    if kept.get("type") == "input_text":
        kept["type"] = "text"
    return kept


@pytest.mark.parametrize("name", ["claude-opus-5-6", "gpt-6.2-sol"])
async def test_what_providers_are_sent(queue, settings, provider, name):
    url, calls = provider
    if name.startswith("claude"):
        model, messages = ChatAnthropic(model=name, api_key="x", base_url=url), "messages"
    else:
        model = ChatOpenAI(model=name, api_key="x", base_url=url, use_responses_api=True)
        messages = "input"
    agent = build_agent(model, AsyncPostgresSaver(queue.pool), queue, make_tools(queue.pool))
    await Memory(queue.pool).add(ALICE, "Likes tea")
    async with serving(Worker(queue, agent, settings)):
        [first] = await finish(queue, await queue.enqueue("one", requested_by=ALICE))
        for text in ("two", "three"):
            again = await queue.enqueue(text, first.thread_id, requested_by=ALICE)
            [done] = await finish(queue, again)
            assert done.error is None
    one, two, three = calls
    assert one["tools"] == two["tools"] and one.get("system") == two.get("system")
    # Everything up to the marked message is the same in the next call, and marked there again.
    marked = [i for i, m in enumerate(two[messages]) if "cache" in str(m)]
    end = marked[-1]
    assert unmarked(three[messages])[:end] == unmarked(two[messages])[:end]
    question, notes = two[messages][end]["content"]
    assert "cache" in str(question) and "Likes tea" in notes["text"]
    assert unmarked(three[messages][end]["content"]) == [unmarked(question)]
    assert "cache" in str(three[messages][end])
    assert str(three).count("Likes tea") == 1 and "signature" not in str(three)
    assert str(three).count("'cache_control'") <= 4
    assert "90% of them cached" in await usage(queue.pool, 1)
