"""Searching documents, with a local stand-in for the Loom that has them."""

import asyncio
import json

import jwt
import pytest_asyncio
import uvicorn
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_request
from scripted import ScriptedModel
from test_custom import ask, sql
from test_personal import ALICE, BOB, NOTE, asked, in_slack, tool_results
from test_worker import finish, serving

from loop_server.agents import CustomBuilder, build_agents
from loop_server.custom import CustomAgents
from loop_server.documents import Documents
from loop_server.loom import write_keys
from loop_server.memory import Memory
from loop_server.worker import Worker

PARTS = ["# Leave\n\n", "## Unused days\n\nFive days carry over.\n"]
JOB = {"name": "handbook", "instructions": "x", "tools": ["documents", "remember"]}


@pytest_asyncio.fixture
async def written(tmp_path):
    """One document in two parts, for whoever has a token from loop."""
    write_keys(tmp_path / "key", tmp_path / "public")
    [key] = json.loads((tmp_path / "public").read_text())["keys"]
    server = FastMCP("documents")

    def check():
        token = get_http_request().headers["authorization"].removeprefix("Bearer ")
        jwt.decode(token, jwt.PyJWK(key).key, ["ES256"], audience="documents", issuer="loop")

    @server.tool
    def search_document_passages(text: str, limit: int) -> str:
        check()
        place = {"key": "leave.md", "title": "Leave", "heading": "Leave > Unused days"}
        found = [{**place, "position": 1, "of": 2, "text": PARTS[1]}] if text == "days" else []
        return json.dumps({"passages": found})

    @server.tool
    def list_document_passages(key: str, offset: int, limit: int) -> str:
        check()
        if key != "leave.md":
            return json.dumps({"found": False, "passages": []})
        parts = PARTS[offset : offset + 1]
        more = offset + 1 < len(PARTS)
        page = {"found": True, "title": "Leave", "total": 2, "count": len(parts), "hasMore": more}
        return json.dumps({**page, "passages": [{"text": part} for part in parts]})

    running = uvicorn.Server(uvicorn.Config(server.http_app(), port=0, log_level="error"))
    task = asyncio.create_task(running.serve())
    while not running.started:
        await asyncio.sleep(0.02)
    url = f"http://127.0.0.1:{running.servers[0].sockets[0].getsockname()[1]}/mcp"
    yield Documents(url, tmp_path / "key")
    running.should_exit = True
    await task


@pytest_asyncio.fixture
async def handbook(queue):
    """Alice's agent that searches documents."""
    agents = CustomAgents(queue.pool)
    await agents.roles.give(ALICE, "builder", "test")
    made = await agents.save(await ask(queue, ALICE), JOB)
    await sql(
        queue, "update runs set status = 'stopped', finished_at = now(), delivered_at = now()"
    )
    return made


def make_worker(queue, settings, model, written):
    return Worker(
        queue,
        None,
        settings,
        build_agents(ScriptedModel(), queue, written=written),
        CustomBuilder(model, queue, written=written).build,
    )


async def say(queue, person, agent, thread_id=None):
    run = await queue.enqueue("hi", thread_id, requested_by=person, agent=agent.key)
    [run] = await finish(queue, run)
    assert run.status == "succeeded", run.error
    return run


async def test_an_agent_finds_a_part_and_reads_on(queue, settings, written, handbook):
    model = ScriptedModel(steps=["search_documents"], args={"words": "days"})
    async with serving(make_worker(queue, settings, model, written)):
        await say(queue, ALICE, handbook)
        model.args = {"words": "holiday"}
        await say(queue, ALICE, handbook)
        model.steps = ["read_document"]
        for args in (
            {"document": "leave.md"},
            {"document": "leave.md", "start": 1},
            {"document": "other.md"},
        ):
            model.args = args
            await say(queue, ALICE, handbook)
    found, nothing, first, second, missing = await tool_results(queue)
    assert "leave.md" in found and "Leave > Unused days" in found and "carry over" in found
    assert "No document" in nothing and "no such document" in missing
    assert "goes on at part 1" in first and "carry over" not in first
    assert "carry over" in second and "its end" in second


async def test_documents_are_for_everyone_and_nobody_has_to_approve(
    queue, settings, written, handbook
):
    model = ScriptedModel(steps=["search_documents"], args={"words": "days"})
    async with serving(make_worker(queue, settings, model, written)):
        first = await say(queue, BOB, handbook)
        await say(queue, ALICE, handbook, first.thread_id)
        await say(queue, None, handbook)
    assert all("carry over" in result for result in await tool_results(queue))


async def test_what_a_document_says_cannot_change_notes(queue, settings, written, handbook):
    model = ScriptedModel(
        steps=["search_documents", "remember"], args={"words": "days"}, args_of={"remember": NOTE}
    )
    async with serving(make_worker(queue, settings, model, written)):
        run = await in_slack(queue, ALICE, "hi", agent=handbook.key)
        action = await asked(queue, run)
        assert action.tool == "remember"
        await queue.decide(run.id, action.id, approve=False, decided_by=ALICE)
        await finish(queue, run)
    assert await Memory(queue.pool).notes(ALICE) == []


async def test_without_loom_the_agent_is_told(queue, settings, written, handbook):
    model = ScriptedModel(steps=["search_documents"], args={"words": "days"})
    gone = Documents("http://127.0.0.1:9/mcp", written.key_file)
    async with serving(make_worker(queue, settings, model, gone)):
        await say(queue, ALICE, handbook)
    assert "could not be searched" in (await tool_results(queue))[0]


async def test_only_agents_made_for_it_get_the_tools(queue, settings, written, handbook):
    agents = CustomAgents(queue.pool)
    plain = await agents.save(
        await ask(queue, ALICE), {**JOB, "name": "plain", "tools": ["remember"]}
    )
    await sql(
        queue, "update runs set status = 'stopped', finished_at = now(), delivered_at = now()"
    )
    for agent, documents, offered in (
        (handbook, written, True),
        (handbook, None, False),
        (plain, written, False),
    ):
        model = ScriptedModel(offered=[])
        async with serving(make_worker(queue, settings, model, documents)):
            await say(queue, ALICE, agent)
        assert ("search_documents" in model.offered) == offered
