import logging
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from loop_server.api import create_app
from loop_server.config import ApiSettings
from loop_server.connect import WithoutQuery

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


def test_codes_stay_out_of_the_log():
    path = "/connect/gmail?state=s&code=secret"
    record = logging.LogRecord(
        "uvicorn.access", 20, "", 0, '%s "%s %s" %d', ("127.0.0.1", "GET", path, 200), None
    )
    assert WithoutQuery().filter(record)
    assert record.getMessage() == '127.0.0.1 "GET /connect/gmail" 200'
