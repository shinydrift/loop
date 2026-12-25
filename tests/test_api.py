from uuid import uuid4

import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from loop_server.api import create_app
from loop_server.config import ApiSettings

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
