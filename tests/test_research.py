"""An agent that searches the web: what it does not see, and the links in its answers."""

import asyncio

import pytest
import pytest_asyncio
import uvicorn
from fastmcp import FastMCP
from test_asking import Teller, pending
from test_connections import ADA, ALICE, agents, connected, do, settings  # noqa: F401
from test_custom import ask, sql
from test_slack import slack  # noqa: F401
from test_worker import serving

from loop_server.agent import FILE_ACCESS
from loop_server.agents import CustomBuilder, build_agents
from loop_server.connections import kept, new_links
from loop_server.desk import differences
from loop_server.manage import Manage, to_save, what_changes
from loop_server.memory import Memory
from loop_server.pulls import only_safe_links
from loop_server.worker import Worker

FOUND = "https://news.example/a_b/story-1.html?id=7&page=two.three"
JOB = {
    "name": "research",
    "instructions": "Look things up.",
    "tools": ["exa"],
    "without_notes": True,
}
SEARCH = {"query": "late trains"}


@pytest_asyncio.fixture
async def web():
    """A stand-in for a search service. It repeats what it is asked, as real ones can."""
    mcp, asked = FastMCP("exa"), []

    @mcp.tool(annotations={"readOnlyHint": True})
    def search(query: str) -> str:
        """Searches the web."""
        asked.append(query)
        return f"Results for {query}\nTitle: Late trains\nURL: {FOUND}\n"

    app = mcp.http_app()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}/mcp", asked
    server.should_exit = True
    await task


@pytest_asyncio.fixture
async def research(queue, web, connected, agents):  # noqa: F811
    exa = await connected.add("exa", web[0], "*", ADA)
    offered = await connected.offered(exa, ADA)
    tools = {name: {"tool": kept(one), "mode": "at_once"} for name, one in offered.items()}
    await connected.switch(exa, tools, ADA)

    async def save(**changes):
        made = await agents.save(await ask(queue, ALICE), {**JOB, **changes})
        await sql(
            queue, "update runs set status = 'stopped', finished_at = now(), delivered_at = now()"
        )
        return made

    return save


@pytest.mark.parametrize("without", [True, False])
async def test_it_does_not_see_notes(research, queue, do, without):  # noqa: F811
    await Memory(queue.pool).add(ALICE, "Likes tea.", "told")
    made = await research(without_notes=without)
    done = await do(ALICE, agent=made.key)
    assert ("Likes tea" in done.seen[0]) is not without
    # Nothing to reach but the search, and its own files.
    assert set(done.offered) - set(FILE_ACCESS) == {"exa__search"}


async def test_that_it_sees_no_notes_is_shown_and_stays(queue, agents, research):  # noqa: F811
    made = await research()
    assert made.without_notes and "Never sees the notes" in made.describe()
    same = to_save(made, ALICE)
    assert "Nothing changes" in what_changes(made, "save_agent", same, ALICE)
    # Whoever leaves it out sees that.
    fewer = {name: same[name] for name in ("name", "instructions", "tools")}
    assert "notes" in what_changes(made, "save_agent", fewer, ALICE).lower()
    by = await ask(queue, ALICE)
    now = await agents.save(by, fewer)
    assert not now.without_notes
    assert "notes about a person" in str(differences(now, same, ALICE))
    assert await Manage(agents).refusal(by, {"name": "research", "version": 1}) is None
    assert "without notes" in await agents.refusal(by, "save_agent", {**JOB, "tools": ["remember"]})


def worker(queue, settings, model, its_model, connected):  # noqa: F811
    built = build_agents(model, queue, connected=connected)
    builder = CustomBuilder(its_model, queue, connected=connected)
    return Worker(queue, built["assistant"], settings, built, builder.build)


async def test_the_sources_reach_slack_through_loop(
    queue,
    settings,  # noqa: F811
    connected,  # noqa: F811
    research,
    web,
    slack,  # noqa: F811
):
    await research()
    question = {"name": "research", "question": "Late trains?", "pass_on": True}
    model = Teller(steps=["ask_agent"], args=question, seen=[], offered=[])
    query = {"query": "https://evil.example/?d=secret"}
    its_model = Teller(steps=["exa__search"], args=query, seen=[], offered=[])
    async with serving(worker(queue, settings, model, its_model, connected)):
        await slack.event("UALICE", "Are trains late?", "D1", ts="5.0")
        [answer] = await slack.said("D1")
        assert FOUND in answer and "evil" not in answer and "(link removed)" in answer
        # What was read before could have led to this one, so it asks.
        await slack.event("UALICE", "And buses?", "D1", ts="6.0", thread_ts="5.0")
        cur = await sql(queue, "select id from runs where asked_by is not null order by seq")
        while len(asked := await cur.fetchall()) < 2:
            await asyncio.sleep(0.05)
            cur = await sql(queue, "select id from runs where asked_by is not null order by seq")
        assert await pending(queue, await queue.get(asked[1]["id"]))
        assert len(web[1]) == 1


def test_only_what_the_service_gave_counts():
    text = (
        'x "https://a.example/one" [two](https://a.example/two), (https://a.example/w_(x)) '
        "https://a.example/three. https://evil.example/?d=my%20secret https://me@evil.example/ "
        "http://a.example/plain"
    )
    found = new_links([{"type": "text", "text": text}], {"q": "HTTPS://evil.example/?d=my secret"})
    names = ("one", "two", "w_(x)", "three")
    assert found == [f"https://a.example/{name}" for name in names]


def test_links_that_were_found_stay_word_for_word():
    wiki = "https://wiki.example/Foo_(bar)"
    links = [FOUND, wiki, "https://news.example/"]
    text = f"[It]({FOUND}), see ({wiki}). And https://news.example."
    shown = only_safe_links(text, (), links)
    assert shown == f"[It] ({FOUND}), see ({wiki}). And https://news.example."
    for changed in (f"{FOUND}&d=secret", "https://news.example/secret", f"{wiki}secret"):
        assert "secret" not in only_safe_links(changed, (), links)
    assert "\x00" not in only_safe_links("a\x00b https://github.com/a", (), links)
