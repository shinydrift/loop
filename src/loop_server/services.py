"""Tools of other services, used with the access of the person the agent works for.

The tools run on the service's own MCP server. Their descriptions are kept here, in
github_tools.json, instead of being asked for each time: so only the tools in that file can be
used, and nobody can change what the agent is told about them.
"""

import json
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from importlib.resources import files
from typing import Any
from uuid import UUID

import httpx2
from fastmcp import Client
from fastmcp.client.auth import BearerAuth
from langchain_core._api import suppress_langchain_beta_warning
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from langgraph.config import get_config
from mcp.types import Tool
from psycopg_pool import AsyncConnectionPool

from loop_server.db import note_outside_text
from loop_server.guard import RUN_KEY, Access
from loop_server.signin import NotConnected, SignIns

with suppress_langchain_beta_warning():
    from langchain.mcp import as_langchain_tool

GITHUB_URL = "https://api.githubcopilot.com/mcp/readonly"
CALL_SECONDS = 60
# Before the names of the tools from loom.py, so that they cannot be taken for others.
LOOM_PREFIX = "loom_"
# And before those that change something. Their approval is for one change, never for reading.
CHANGE_PREFIX = "change_"

GITHUB_TOOLS = [
    Tool.model_validate(tool)
    for tool in json.loads((files("loop_server") / "github_tools.json").read_text())
]
# They only read, so they may run at once.
ACCESS = {tool.name: Access.ALLOW for tool in GITHUB_TOOLS}


def service_of(tool: str) -> str | None:
    """The service that a tool reads with the access of the person the agent works for."""
    if tool in ACCESS:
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
    pool: AsyncConnectionPool, run_id: UUID, person: str, source: str = "other"
) -> None:
    """This part of the conversation becomes this person's alone: it will hold what they can read.

    When someone else goes on with the conversation, Conversations.enter begins a new part. The same
    goes for the one that the question came from, if the assistant asked, as the answer goes there.
    """
    async with pool.connection() as conn, conn.transaction():
        # Not an asker that was stopped, as someone else may be going on there by now.
        cur = await conn.execute(
            "select id from runs where id = %s or finished_at is null "
            "and id = (select asked_by from runs where id = %s)",
            (run_id, run_id),
        )
        runs = [row["id"] for row in await cur.fetchall()]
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


def github_tools(
    pool: AsyncConnectionPool, sign_ins: SignIns | None, server: Any = GITHUB_URL
) -> list[BaseTool]:
    return [_personal(tool, pool, sign_ins, server) for tool in GITHUB_TOOLS]


def _personal(
    remote: Tool, pool: AsyncConnectionPool, sign_ins: SignIns | None, server: Any
) -> BaseTool:
    async def call(**arguments: Any) -> Any:
        if sign_ins is None or sign_ins.github is None:
            raise ToolException("GitHub sign-in is not set up on this server.")
        run_id = UUID(get_config()["metadata"][RUN_KEY])
        person = await person_of(pool, run_id)
        try:
            token = await sign_ins.token(person)
        except NotConnected as error:
            raise ToolException(str(error)) from None
        await make_private(pool, run_id, person)
        client = Client(server, auth=BearerAuth(token), timeout=CALL_SECONDS)
        try:
            async with listed(client):
                # Called directly, so that its errors, which never repeat a token, count as errors
                # here.
                tool = await as_langchain_tool(remote, client)
                content, _ = await tool.coroutine(**arguments)
        except NotListed as error:
            raise ToolException(f"GitHub did not answer as expected ({error}).") from None
        return content

    return StructuredTool(
        name=remote.name,
        description=f"GitHub: {remote.description}",
        args_schema=remote.input_schema,
        coroutine=call,
        handle_tool_error=True,
    )
