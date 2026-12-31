"""What the tools of other systems have in common: whose access they use, and what is remembered
about a conversation that holds what they returned."""

import json
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from importlib.resources import files
from uuid import UUID

import httpx2
from fastmcp import Client
from langchain_core._api import suppress_langchain_beta_warning
from langchain_core.tools import ToolException
from mcp.types import Tool
from psycopg_pool import AsyncConnectionPool

from loop_server.db import note_outside_text

with suppress_langchain_beta_warning():
    pass

# Before the names of the tools from loom.py, so that they cannot be taken for others.
LOOM_PREFIX = "loom_"
# And before those that change something. Their approval is for one change, never for reading.
CHANGE_PREFIX = "change_"

# The tools of GitHub that come with loop, which only read. See add_github in db.py.
GITHUB_READS = frozenset(
    tool["name"] for tool in json.loads((files("loop_server") / "github_tools.json").read_text())
)
# Whose names are not written as in a connection.
TITLES = {"github": "GitHub"}


def title_of(connection: str) -> str:
    """What people call a connection."""
    return TITLES.get(connection, connection)


def service_of(tool: str) -> str | None:
    """The service that a tool reads with the access of the person the agent works for."""
    # GitHub is a connection now. The record still has its tools under these names.
    if tool in GITHUB_READS:
        return "GitHub"
    return "Loom" if tool.startswith(LOOM_PREFIX) else None


async def person_of(pool: AsyncConnectionPool, run_id: UUID) -> str:
    """Whom this run works for. From the run, so that no message can claim to be someone else."""
    async with pool.connection() as conn:
        cur = await conn.execute("select requested_by from runs where id = %s", (run_id,))
        person = (await cur.fetchone())["requested_by"]
    if not person:
        raise ToolException("Nobody's access can be used here. This only works in Slack.")
    return person


async def make_private(
    pool: AsyncConnectionPool, run_id: UUID, person: str, source: str | None = "other"
) -> None:
    """This part of the conversation becomes this person's alone: it will hold what they can read.

    When someone else goes on with the conversation, Conversations.enter begins a new part. The same
    goes for the one that the question came from, if the assistant asked, as the answer goes there.

    source: where text from others comes from, or None if there is none in it.
    """
    async with pool.connection() as conn, conn.transaction():
        # Not an asker that was stopped, as someone else may be going on there by now.
        cur = await conn.execute(
            "select id from runs where id = %s or finished_at is null "
            "and id = (select asked_by from runs where id = %s)",
            (run_id, run_id),
        )
        runs = [row["id"] for row in await cur.fetchall()]
        # An agent can look up several things at once. If two of these calls took the two threads in
        # a different order, each would wait for the other, and the database would end one.
        await conn.execute(
            "select 1 from threads where id in (select thread_id from runs where id = any(%s)) "
            "order by id for no key update",
            (runs,),
        )
        cur = await conn.execute(
            "update threads t set private_to = %s from runs r "
            "where r.id = any(%s) and t.id = r.thread_id "
            "and coalesce(t.private_to, %s) = %s",
            (person, runs, person, person),
        )
        if cur.rowcount < len(runs):
            # enter() prevents this. Better no answer than one that mixes two people's access.
            raise ToolException("This conversation holds what someone else's access could read.")
        # Before the call, so that a crash cannot leave the text without the mark.
        if source:
            await note_outside_text(conn, run_id, source)


@asynccontextmanager
async def listed(client: Client) -> AsyncIterator[dict[str, Tool]]:
    """The tools that a service has now, with the connection open to call them.

    A service can want some arguments of a call in the headers too, as GitHub does with owner and
    repo. The library only sends those for tools that were listed on the same connection.
    """
    async with AsyncExitStack() as stack:
        try:
            await stack.enter_async_context(client)
            tools = {tool.name: tool for tool in await client.list_tools()}
        except Exception as error:
            raise NotListed(error) from None
        yield tools


class NotListed(Exception):
    """The service could not be reached, or did not list its tools."""

    def __init__(self, error: Exception) -> None:
        # The library wraps what went wrong while connecting. Its text can hold an address or a key.
        found = error.__cause__ if isinstance(error.__cause__, httpx2.HTTPError) else error
        super().__init__(type(found).__name__)
