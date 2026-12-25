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
