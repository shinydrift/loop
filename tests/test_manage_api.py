"""Keys that people make for themselves, and what they can set up through the API."""

from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessage
from scripted import ScriptedModel
from test_agent_pages import ADMIN, ANN, BOB, CAROL, OTHER, agents, visiting  # noqa: F401
from test_connections import tracker  # noqa: F401
from test_custom import sql
from test_knowledge import known  # noqa: F401
from test_whole_skills import LOGO, zipped
from test_whole_skills import MAIN as SKILL

from loop_server.api import create_app
from loop_server.config import ApiSettings
from loop_server.custom import Refused
from loop_server.keys import MAX_KEYS, Keys
from loop_server.leavers import end_all
from loop_server.models import Models

MAIN = "the-key-that-sees-everything"
USUAL = "anthropic:claude-sonnet-5-6"


@pytest_asyncio.fixture
async def call(queue, agents, database_url, known):  # noqa: F811
    settings = ApiSettings(
        database_url=database_url,
        api_key=MAIN,
        model=USUAL,
        knowledge_url=known.url,
        loom_key_file=known.key_file,
        internal_hosts=["127.0.0.1"],
    )

    def make(settings):
        if settings.model not in (USUAL, OTHER):
            raise ValueError("No key for it.")
        return ScriptedModel(messages=iter([AIMessage("")]))

    app, keys = create_app(settings, Models(settings, make)), Keys(queue.pool)
    secrets = {None: MAIN, "nobody": "loop_nothing"}
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
    ):

        async def call(who, method, path, status=200, read_only=False, **body):
            if (who, read_only) not in secrets and who not in (None, "nobody"):
                secrets[who, read_only] = await keys.make(who, "test", 7, read_only)
            secret = secrets.get((who, read_only)) or secrets[who]
            headers = {"Authorization": f"Bearer {secret}"}
            sent = {"content": body["raw"]} if "raw" in body else {"json": body or None}
            answer = await client.request(method, path, **sent, headers=headers)
            assert answer.status_code == status, answer.text
            if answer.headers.get("content-type") == "application/octet-stream":
                return answer.content
            return answer.json() if answer.content else None

        yield call


async def test_a_key_works_until_it_is_removed_runs_out_or_its_person_leaves(queue, call):
    keys = Keys(queue.pool)
    await call(ANN, "GET", "/threads")
    [key] = await keys.of(ANN)
    assert key.last_used_at and not key.read_only
    with pytest.raises(Refused):
        await keys.remove(BOB, key.id)
    await keys.remove(ANN, key.id)
    await call(ANN, "GET", "/threads", 401)

    await call(BOB, "GET", "/threads")
    await sql(queue, "update api_keys set expires_at = now() - interval '1 second'")
    await call(BOB, "GET", "/threads", 401)
    assert await keys.of(BOB) == []

    await call(CAROL, "GET", "/threads")
    await end_all(queue.pool, CAROL)
    await call(CAROL, "GET", "/threads", 401)
    await call("nobody", "GET", "/threads", 401)


async def test_the_database_does_not_have_the_key(queue):
    secret = await Keys(queue.pool).make(ANN, "a script", 30, True)
    async with queue.pool.connection() as conn:
        row = await (await conn.execute("select api_keys::text as all from api_keys")).fetchone()
    assert secret not in row["all"] and secret.encode().hex() not in row["all"]
    for name, days in ((" ", 30), ("x" * 61, 30), ("x", 10_000), ("x", 0)):
        with pytest.raises(Refused):
            await Keys(queue.pool).make(ANN, name, days, True)
    for _ in range(MAX_KEYS - 1):
        await Keys(queue.pool).make(ANN, "more", 7, True)
    with pytest.raises(Refused):
        await Keys(queue.pool).make(ANN, "too many", 7, True)


async def test_a_key_for_reading_changes_nothing(queue, call):
    run = await call(ADMIN, "POST", "/runs", 202, message="hi")
    url = f"/runs/{run['id']}"
    changes = [
        ("POST", "/runs", {"message": "x"}),
        ("POST", f"{url}/stop", {}),
        ("POST", f"{url}/actions/{uuid4()}/decision", {"approve": True}),
        ("POST", "/agents", {"name": "x1", "instructions": "x"}),
        ("PUT", f"/people/{BOB}", {"role": "admin"}),
        ("DELETE", "/settings/limits", {}),
    ]
    for method, path, body in changes:
        await call(ADMIN, method, path, 403, read_only=True, **body)
    for path in (url, "/threads", "/waiting", "/agents", "/people", "/settings", "/skills"):
        await call(ADMIN, "GET", path, read_only=True)
    # No route that changes something is left out.
    app = create_app(ApiSettings(_env_file=None, database_url="x", api_key=MAIN))
    paths = app.openapi()["paths"]
    routes = {(m.upper(), path) for path, found in paths.items() for m in found if m != "get"}
    assert len(routes) > 20
    for method, path in routes:
        path = path.replace("{run_id}", run["id"]).replace("{action_id}", str(uuid4()))
        await call(ADMIN, method, path.replace("{", "").replace("}", ""), 403, read_only=True)
        await call("nobody", method, path.replace("{", "").replace("}", ""), 401)


async def test_the_key_of_nobody_sets_nothing_up(call):
    await call(None, "GET", "/agents")
    await call(None, "GET", "/threads?agent=a%00", 400)
    for method, path in (("GET", "/settings"), ("GET", "/agents/loop"), ("DELETE", "/skills/x")):
        await call(None, method, path, 403)


async def test_a_builder_sets_up_an_agent(queue, agents, call):  # noqa: F811
    job = {"instructions": "Find late orders.", "tools": ["loom"]}
    made = await call(ANN, "POST", "/agents", 201, name="late", **job)
    assert (made["owner"], made["tools"], made["model"]) == (ANN, ["loom"], USUAL)
    assert made["takes_messages"] and made["can_change"]
    said = await call(BOB, "POST", "/agents", 400, name="late", **job)
    assert "taken" in said["detail"]
    await call(CAROL, "POST", "/agents", 400, name="mine", **job)
    await call(ANN, "POST", "/agents", 422, name="other", instruction="x")

    changed = await call(ANN, "PATCH", "/agents/late", instructions="Be brief.")
    assert changed["instructions"] == "Be brief." and changed["tools"] == ["loom"]
    assert [one["number"] for one in changed["versions"]] == [2, 1]
    # The same again makes no version, and one that is based on an older one is refused.
    again = await call(ANN, "PATCH", "/agents/late", instructions="Be brief.")
    assert again["version"] == changed["version"]
    await call(ANN, "PATCH", "/agents/late", 409, tools=[], version=made["version"])
    await call(ANN, "PATCH", "/agents/late", 400, tools=["nothing"])
    await call(ANN, "PATCH", "/agents/late", 400, instructions="a\0b", channel="C1\0")
    await call(BOB, "PATCH", "/agents/late", 400, tools=[])
    back = await call(ANN, "POST", "/agents/late/restore", number=1)
    assert back["instructions"] == "Find late orders."

    assert (await call(ANN, "PUT", "/agents/late/paused", paused=True))["paused"]
    await call(ANN, "POST", "/runs", 409, message="hi", agent="late")
    assert not (await call(ANN, "PUT", "/agents/late/paused", paused=False))["paused"]
    assert (await call(ANN, "PUT", "/agents/late/name", name="orders"))["name"] == "orders"
    await call(ANN, "GET", "/agents/late", 404)
    await call(ANN, "PUT", "/agents/orders/model", 403, model=OTHER)
    assert (await call(ADMIN, "PUT", "/agents/orders/model", model=OTHER))["model"] == OTHER
    assert (await call(ANN, "PUT", "/agents/orders/owner", owner=BOB))["owner"] == BOB
    await call(ANN, "DELETE", "/agents/orders", 400)
    await call(BOB, "DELETE", "/agents/orders", 204)
    assert await agents.named("orders") is None


async def test_an_agent_that_runs_by_itself(queue, call):
    job = {"instructions": "Say hello.", "cron": "0 9 * * 1-5"}
    assert "Slack" in (await call(ANN, "POST", "/agents", 400, name="hello", **job))["detail"]
    talk = await queue.enqueue("hi", requested_by=ANN, idempotency_key="slack:1")
    await sql(
        queue,
        "insert into slack_conversations (thread_id, channel, thread_ts) values (%s, 'C1', '1')",
        talk.thread_id,
    )
    assert [one["channel"] for one in await call(ANN, "GET", "/channels")] == ["C1"]
    assert await call(BOB, "GET", "/channels") == []
    made = await call(ANN, "POST", "/agents", 201, name="hello", channel="C1", **job)
    assert made["channel"] == "C1" and made["next_at"] and made["runs_as"] == ANN
    await call(BOB, "POST", "/agents", 400, name="there", channel="C1", **job)
    waits = await call(ANN, "PATCH", "/agents/hello", runs_as=BOB)
    assert waits["waits_for"] == BOB
    asked = {"agree": True, "version": waits["version"]}
    await call(ANN, "POST", "/agents/hello/agree", 400, **asked)
    assert (await call(BOB, "POST", "/agents/hello/agree", **asked))["waits_for"] is None
    quiet = await call(ANN, "PATCH", "/agents/hello", cron=None)
    assert quiet["cron"] is None and quiet["runs_as"] is None and quiet["starts_by"] is None


async def test_what_an_agent_knows(call):
    job = {"instructions": "Answer.", "tools": ["knowledge"]}
    await call(ANN, "POST", "/agents", 201, name="shop", **job)
    path = "/agents/shop/knowledge"
    taught = await call(ANN, "POST", path, 201, text="We close at six.")
    [entry] = taught["knows"]
    assert (entry["text"], entry["added_by"]) == ("We close at six.", ANN)
    await call(ANN, "DELETE", f"{path}/nothing", 404)
    await call(ANN, "DELETE", f"{path}/{entry['id']}", 204)
    assert (await call(ANN, "GET", "/agents/shop"))["knows"] == []


async def test_skills_people_and_settings_are_for_admins(call):
    skill = {"description": "How to greet", "text": "Say hello."}
    await call(ANN, "PUT", "/skills/greeting", 403, **skill)
    assert (await call(ADMIN, "PUT", "/skills/greeting", **skill))["saved_by"] == ADMIN
    assert (await call(ANN, "GET", "/skills/greeting"))["text"] == "Say hello."
    await call(ADMIN, "DELETE", "/skills/greeting", 204)
    await call(ADMIN, "DELETE", "/skills/greeting", 404)

    await call(ANN, "PUT", f"/people/{CAROL}", 403, role="builder")
    people = await call(ADMIN, "PUT", f"/people/{CAROL}", role="builder")
    assert {one["person"]: one["role"] for one in people}[CAROL] == "builder"
    await call(ADMIN, "PUT", f"/people/{ADMIN}", 400, role="member")
    await call(ADMIN, "PUT", f"/people/{CAROL}", 422, role="owner")

    await call(ANN, "PATCH", "/settings/loop", 403, wishes="Be mine.")
    now = await call(ADMIN, "PATCH", "/settings/loop", wishes="Be brief.")
    assert now["wishes"] == "Be brief." and OTHER in now["models"]
    assert (await call(ANN, "GET", "/settings"))["models"] == []
    now = await call(ADMIN, "PATCH", "/settings/limits", day=12.5)
    limits = {one["name"]: one for one in now["limits"]}
    assert limits["day"]["now"] == "$12.50" and limits["run"]["now"] == limits["run"]["default"]
    await call(ADMIN, "PATCH", "/settings/limits", 400, day=-1)
    now = await call(ADMIN, "DELETE", "/settings/limits")
    assert all(one["now"] == one["default"] for one in now["limits"])
    assert (await call(ADMIN, "PUT", "/settings/model", model=OTHER))["model"] == OTHER
    assert (await call(ADMIN, "PUT", "/settings/model", model=None))["model"] == USUAL


async def test_connections(call, tracker):  # noqa: F811
    tracker.sign_in = "none"
    there = {"name": "tracker", "url": f"{tracker.url}/mcp"}
    await call(ANN, "POST", "/connections", 403, **there)
    made = await call(ADMIN, "POST", "/connections", 201, **there)
    off = [one["name"] for one in made["tools"]]
    assert off and {one["mode"] for one in made["tools"]} == {"off"}
    path = "/connections/tracker"
    now = await call(ADMIN, "PATCH", f"{path}/tools", tools={off[0]: "ask"})
    assert {one["name"]: one["mode"] for one in now["tools"]}[off[0]] == "ask"
    await call(ADMIN, "PATCH", f"{path}/tools", 400, tools={"nothing": "ask"})
    await call(ADMIN, "PATCH", f"{path}/tools", 422, tools={off[0]: "sometimes"})
    listed = (await call(ANN, "GET", "/connections"))[-1]
    assert [one["name"] for one in listed["tools"]] == [off[0]]
    await call(ADMIN, "DELETE", path, 204)
    await call(ADMIN, "GET", path, 404)


async def test_making_keys_in_the_browser(queue, agents, database_url):  # noqa: F811
    keys = Keys(queue.pool)
    async with visiting(queue, database_url) as enter:
        ann, bob = await enter(ANN), await enter(BOB)
        await ann.get("/settings?tab=you")
        await ann.send("/settings", do="add_key", name="My script", days="30", may="read")
        secret = ann.data["new_key"]
        assert ann.data["tab"] == "you" and (await keys.find(secret)).person == ANN
        assert ann.page.headers["cache-control"] == "no-store"
        assert secret not in await ann.get("/settings?tab=you")
        [shown] = ann.data["keys"]
        assert shown["name"] == "My script" and shown["read_only"]
        for wrong in ({"name": ""}, {"name": "x", "days": "3650"}, {"name": "x", "days": "x"}):
            await ann.send("/settings", do="add_key", **wrong)
            assert ann.page.status_code == 400
            await ann.get("/settings?tab=you")
        assert "My script" not in await bob.get("/settings?tab=you")
        await bob.send("/settings", do="remove_key", id=shown["id"])
        assert bob.page.status_code == 400 and await keys.find(secret)
        await ann.send("/settings", do="remove_key", id=shown["id"])
        assert ann.page.status_code == 303 and await keys.find(secret) is None


async def test_whole_skills_come_as_zip_files(call):
    data = zipped({"pdf/SKILL.md": SKILL, "pdf/logo.png": LOGO})
    await call(ANN, "POST", "/skills", 403, raw=data)
    made = await call(ADMIN, "POST", "/skills", 201, raw=data)
    assert (made["name"], made["files"], made["metadata"]) == ("pdf", {"logo.png": 6}, {})
    assert "name" in (await call(ADMIN, "POST", "/skills", 400, raw=data))["detail"]
    await call(ADMIN, "POST", "/skills?replace=true", 201, raw=data)
    assert "zip" in (await call(ADMIN, "POST", "/skills", 400, raw=b"x"))["detail"]
    path = "/skills/pdf/files/scripts/a.py"
    await call(ANN, "PUT", path, 403, raw=b"print(1)")
    assert "scripts/a.py" in (await call(ADMIN, "PUT", path, raw=b"print(1)"))["files"]
    await call(ADMIN, "PUT", "/skills/nope/files/a", 404, raw=b"x")
    assert await call(ANN, "GET", path) == b"print(1)"
    assert await call(ANN, "GET", "/skills/pdf/files/logo.png") == LOGO
    await call(ADMIN, "DELETE", path, 204)
    await call(ANN, "GET", path, 404)
