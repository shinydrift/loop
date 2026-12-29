import asyncio
import json
import logging
import re
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from pydantic import ValidationError
from scripted import ScriptedModel
from test_worker import serving

from loop_server import live
from loop_server.agent import build_agent, current_time
from loop_server.api import create_app
from loop_server.config import ApiSettings
from loop_server.connect import WithoutQuery
from loop_server.custom import CustomAgents, Person
from loop_server.guard import Access
from loop_server.worker import Worker

KEY = "test-key-for-this-app"


@pytest_asyncio.fixture
async def client(queue, database_url):
    app = create_app(ApiSettings(database_url=database_url, api_key=KEY))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {KEY}"},
        ) as client,
    ):
        yield client


async def test_queue_and_read_a_run(client):
    created = await client.post("/runs", json={"message": "hi"})
    assert created.status_code == 202
    run = created.json()
    assert run["status"] == "queued"
    assert (await client.get(f"/runs/{run['id']}")).json() == run
    assert (await client.get(f"/threads/{run['thread_id']}/runs")).json() == [run]
    assert (await client.get(f"/runs/{uuid4()}")).status_code == 404


async def test_repeating_an_idempotency_key(client, queue):
    headers = {"Idempotency-Key": "abc"}
    first = await client.post("/runs", json={"message": "hi"}, headers=headers)
    again = await client.post("/runs", json={"message": "hi"}, headers=headers)
    changed = await client.post("/runs", json={"message": "bye"}, headers=headers)
    assert first.json()["id"] == again.json()["id"]
    assert changed.status_code == 409
    async with queue.pool.connection() as conn:
        counts = await (await conn.execute("select count(*) as n from threads")).fetchone()
    assert counts["n"] == 1


async def test_api_key_is_required(client):
    for headers in ({"Authorization": ""}, {"Authorization": "Bearer wrong"}):
        response = await client.post("/runs", json={"message": "hi"}, headers=headers)
        assert response.status_code == 401
    assert (await client.get("/healthz", headers={"Authorization": ""})).status_code == 200


async def test_decide_stop_and_read_the_log(client, queue):
    run = (await client.post("/runs", json={"message": "hi"})).json()
    url = f"/runs/{run['id']}"
    claimed = await queue.claim(30, 5)
    action = await queue.propose_action(claimed.id, "call-1", "send", {"to": "bob"})
    await queue.wait(claimed)

    [shown] = (await client.get(f"{url}/actions")).json()
    assert (shown["tool"], shown["args"], shown["status"]) == ("send", {"to": "bob"}, "pending")
    decision = f"{url}/actions/{action.id}/decision"
    assert (await client.post(decision, json={"approve": True})).json()["status"] == "approved"
    assert (await client.post(decision, json={"approve": False})).status_code == 409
    missing = f"{url}/actions/{uuid4()}/decision"
    assert (await client.post(missing, json={"approve": True})).status_code == 404

    assert (await client.post(f"{url}/stop")).json()["status"] == "stopped"
    assert (await client.post(f"{url}/stop")).status_code == 200
    log = [event["kind"] for event in (await client.get(f"{url}/events")).json()]
    assert log == [
        "started",
        "approval_requested",
        "waiting",
        "approved",
        "stop_requested",
        "stopped",
    ]


async def test_new_endpoints_need_the_api_key(client):
    base = f"/runs/{uuid4()}"
    for method, path in [
        ("GET", "/actions"),
        ("GET", "/events"),
        ("POST", "/stop"),
        ("POST", f"/actions/{uuid4()}/decision"),
    ]:
        response = await client.request(method, base + path, headers={"Authorization": ""})
        assert response.status_code == 401


ANN, BEN = "ann@acme.test", "ben@acme.test"


async def test_a_persons_key_reaches_only_what_is_theirs(queue, database_url):
    keys = f"{ANN}={'a' * 16}, Ben@acme.test={'b' * 16}"
    app = create_app(ApiSettings(database_url=database_url, api_key=KEY, api_keys=keys))
    ann, ben, everyone = ({"Authorization": f"Bearer {k}"} for k in ("a" * 16, "b" * 16, KEY))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
    ):
        again = {"Idempotency-Key": "k"}
        run = (await client.post("/runs", json={"message": "hi"}, headers=ann | again)).json()
        other = (await client.post("/runs", json={"message": "hi"}, headers=ben | again)).json()
        assert run["id"] != other["id"]
        saved = await queue.get(run["id"])
        assert saved.requested_by == ANN
        claimed = await queue.claim(30, 5)
        action = await queue.propose_action(claimed.id, "call-1", "send", {})
        url, thread = f"/runs/{run['id']}", run["thread_id"]
        decision = f"{url}/actions/{action.id}/decision"
        for method, path, body in (
            ("GET", url, None),
            ("GET", f"{url}/actions", None),
            ("GET", f"{url}/events", None),
            ("POST", f"{url}/stop", None),
            ("POST", decision, {"approve": True}),
            ("POST", "/runs", {"message": "x", "thread_id": thread}),
        ):
            answer = await client.request(method, path, json=body, headers=ben)
            assert answer.status_code == 404, path
        assert (await client.get(f"/threads/{thread}/runs", headers=ben)).json() == []
        assert len((await client.get(f"/threads/{thread}/runs", headers=ann)).json()) == 1
        assert (await client.get(url, headers=everyone)).status_code == 200
        assert (await client.post(decision, json={"approve": True}, headers=ann)).is_success
        [decided] = await queue.list_actions(claimed.id)
        assert decided.decided_by == ANN


@pytest.mark.parametrize(
    "keys", ["ann@acme.test=short", "ann=" + "a" * 16, f"{ANN}={'a' * 16}," * 2]
)
def test_keys_have_to_be_good(keys):
    with pytest.raises(ValidationError) as error:
        ApiSettings(_env_file=None, database_url="x", api_key=KEY, api_keys=keys)
    assert "a" * 16 not in str(error.value.errors(include_input=False)[0]["msg"])


async def test_a_message_goes_to_the_agent_that_the_conversation_began_with(client, queue):
    first = await queue.enqueue("New pull request", agent="pull_requests")
    body = {"message": "and?", "thread_id": str(first.thread_id)}
    run = (await client.post("/runs", json=body)).json()
    assert (await queue.get(run["id"])).agent == "pull_requests"


async def events_of(client, url, headers=None):
    async with client.stream("GET", url, headers=headers) as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        return read_events((await response.aread()).decode())


def read_events(text):
    found = []
    for block in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        if "event" in fields:
            found.append((fields["event"], json.loads(fields["data"]), fields.get("id")))
    return found


class TalkingModel(ScriptedModel):
    """Writes its answer in pieces."""

    async def _astream(self, messages, stop=None, run_manager=None, **kwargs):
        whole = self._generate(messages).generations[0].message
        for word in re.findall(r"\S+\s*", whole.text):
            yield ChatGenerationChunk(message=AIMessageChunk(word))
            await asyncio.sleep(0.05)
        calls = [
            {"name": c["name"], "args": json.dumps(c["args"]), "id": c["id"], "index": i}
            for i, c in enumerate(whole.tool_calls)
        ]
        yield ChatGenerationChunk(
            message=AIMessageChunk("", tool_call_chunks=calls, usage_metadata=whole.usage_metadata)
        )


def text_of(events):
    text, starts = "", 0
    for name, data, _ in events:
        if name == "text":
            text = data["text"] if data["new"] else text + data["text"]
            starts += data["new"]
    return text, starts


@pytest.mark.parametrize("model", [TalkingModel, ScriptedModel])
async def test_following_an_answer_while_it_is_written(client, queue, settings, monkeypatch, model):
    monkeypatch.setattr(live, "SECONDS", 0.05)
    monkeypatch.setattr(live, "IDLE_SECONDS", 0.05)

    agent = build_agent(
        model(steps=["current_time"], args={"timezone": "UTC"}),
        AsyncPostgresSaver(queue.pool),
        queue,
        [current_time],
        {"current_time": Access.ASK},
    )
    message = "Tell me, what time is it over there just now?"
    async with serving(Worker(queue, agent, settings)):
        run = (await client.post("/runs", json={"message": message})).json()
        url = f"/runs/{run['id']}"
        following = asyncio.create_task(events_of(client, f"{url}/stream"))
        async with asyncio.timeout(10):
            while not (asked := (await client.get("/waiting")).json()):
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.2)
            decision = f"/runs/{asked[0]['run_id']}/actions/{asked[0]['id']}/decision"
            assert (await client.post(decision, json={"approve": True})).is_success
            events = await following
    names = [name for name, *_ in events]
    assert names[0] == "status" and names[-1] == "done" and names.count("done") == 1
    [waiting] = [data for name, data, _ in events if name == "waiting"]
    assert [one["id"] for one in waiting["actions"]] == [asked[0]["id"]]
    done = events[-1][1]
    assert done["status"] == "succeeded" and done["output"] == f"answer 1: {message}"
    assert text_of(events) == (done["output"], 1)
    assert (names.count("text") > 3) is (model is TalkingModel)
    steps = [(data["kind"], id) for name, data, id in events if name == "step"]
    log = (await client.get(f"{url}/events")).json()
    assert [kind for kind, _ in steps] == [one["kind"] for one in log]

    # Whoever comes back later gets only the steps that they missed, and the whole answer.
    later = await events_of(client, f"{url}/stream", {"Last-Event-ID": steps[-2][1]})
    assert [name for name, *_ in later].count("step") == 1
    assert text_of(later) == (done["output"], 1)
    async with queue.pool.connection() as conn:
        await live.clear(queue.pool)
        cur = await conn.execute("select count(*) as n from live_answers")
        assert (await cur.fetchone())["n"] == 0


async def test_a_message_can_be_followed_at_once(client, queue, monkeypatch):
    monkeypatch.setattr(live, "IDLE_SECONDS", 0.05)
    headers = {"Accept": "text/event-stream", "Idempotency-Key": "k"}

    async def stop():
        async with asyncio.timeout(10):
            while not (found := (await client.get("/threads")).json()["threads"]):
                await asyncio.sleep(0.05)
        await client.post(f"/runs/{found[0]['run_id']}/stop")

    stopping = asyncio.create_task(stop())
    response = await client.post("/runs", json={"message": "hi"}, headers=headers)
    await stopping
    events = read_events(response.text)
    assert events[0][:1] == ("status",) and events[0][1]["status"] == "queued"
    assert events[-1][0] == "done" and events[-1][1]["status"] == "stopped"


async def test_choosing_an_agent(client, queue):
    agents = CustomAgents(queue.pool)
    async with queue.pool.connection() as conn:
        await conn.execute("insert into roles values (%s, 'admin', 'test')", (ANN,))
    for name in ("sales", "hidden", "resting"):
        args = {"name": name, "instructions": "Sell.", "tools": []}
        await agents.save(Person(ANN), args)
    async with queue.pool.connection() as conn:
        await conn.execute(
            "update custom_agent_versions set watches_inbox = true "
            "where agent_id = (select id from custom_agents where name = 'hidden')"
        )
        await conn.execute("update custom_agents set paused_at = now() where name = 'resting'")
    listed = {one["name"]: one for one in (await client.get("/agents")).json()}
    assert list(listed) == ["loop", "resting", "sales"]
    assert [one["takes_messages"] for one in listed.values()] == [True, False, True]

    async def send(**body):
        return await client.post("/runs", json={"message": "hi", **body})

    run = (await send(agent="sales")).json()
    assert run["agent"] == "sales"
    assert (await queue.get(run["id"])).agent == (await agents.named("sales")).key
    more = (await send(thread_id=run["thread_id"])).json()
    assert more["agent"] == "sales"
    assert (await send(thread_id=run["thread_id"], agent="sales")).status_code == 202
    assert (await send(thread_id=run["thread_id"], agent="loop")).status_code == 409
    assert (await send(agent="loop")).json()["agent"] == "loop"
    assert (await send(agent="hidden")).status_code == 404
    assert (await send(agent="nobody")).status_code == 404
    assert (await send(agent="resting")).status_code == 409
    # The agent decides on its model.
    assert (await send(model="anthropic:claude-opus-5-6")).status_code == 422
    found = (await client.get("/threads", params={"agent": "sales"})).json()["threads"]
    assert [one["thread_id"] for one in found] == [run["thread_id"]]


async def test_lists_hold_only_what_is_theirs(queue, database_url):
    keys = f"{ANN}={'a' * 16},{BEN}={'b' * 16}"
    app = create_app(ApiSettings(database_url=database_url, api_key=KEY, api_keys=keys))
    ann, ben, everyone = ({"Authorization": f"Bearer {k}"} for k in ("a" * 16, "b" * 16, KEY))
    async with queue.pool.connection() as conn:
        # Not even an admin sees more with a key.
        await conn.execute("insert into roles values (%s, 'admin', 'test')", (BEN,))
        await conn.execute(
            "insert into notes (owner, source, text) values (%s, 'told', 'Likes tea')", (ANN,)
        )
        note = (await (await conn.execute("select id from notes")).fetchone())["id"]
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
    ):
        run = (await client.post("/runs", json={"message": "Forget it"}, headers=ann)).json()
        claimed = await queue.claim(30, 5)
        await queue.propose_action(claimed.id, "call-1", "forget", {"note_id": note})
        await queue.wait(claimed)
        for path in ("/threads", "/threads?show=waiting"):
            seen = [(await client.get(path, headers=who)).json() for who in (ann, ben, everyone)]
            assert [len(one["threads"]) for one in seen] == [1, 0, 1]
        [mine] = seen[0]["threads"]
        assert mine["run_id"] == run["id"] and mine["needs_answer"]
        seen = [(await client.get("/waiting", headers=who)).json() for who in (ann, ben, everyone)]
        assert [len(one) for one in seen] == [1, 0, 1]
        assert "Likes tea" in seen[0][0]["text"] and "Likes tea" not in seen[2][0]["text"]
        assert (await client.get(f"/runs/{run['id']}/stream", headers=ben)).status_code == 404
        for path in ("/threads", "/waiting", "/agents", f"/runs/{run['id']}/stream"):
            assert (await client.get(path)).status_code == 401


def test_codes_stay_out_of_the_log():
    path = "/connect/gmail?state=s&code=secret"
    record = logging.LogRecord(
        "uvicorn.access", 20, "", 0, '%s "%s %s" %d', ("127.0.0.1", "GET", path, 200), None
    )
    assert WithoutQuery().filter(record)
    assert record.getMessage() == '127.0.0.1 "GET /connect/gmail" 200'
