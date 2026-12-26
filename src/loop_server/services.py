"""Tools of other services, used with the access of the person the agent works for.

The tools run on the service's own MCP server. Their descriptions are kept here, in
github_tools.json, instead of being asked for each time: so only the tools in that file can be
used, and nobody can change what the agent is told about them.
"""

import json
from importlib.resources import files
from typing import Any
from uuid import UUID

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

GITHUB_TOOLS = [
    Tool.model_validate(tool)
    for tool in json.loads((files("loop_server") / "github_tools.json").read_text())
]
# They only read, so they may run at once.
ACCESS = {tool.name: Access.ALLOW for tool in GITHUB_TOOLS}


class OthersAccess(Exception):
    """The conversation holds what someone else's account could read."""


async def check_private(pool: AsyncConnectionPool, thread_id: UUID, person: str | None) -> None:
    async with pool.connection() as conn:
        cur = await conn.execute("select private_to from threads where id = %s", (thread_id,))
        owner = (await cur.fetchone())["private_to"]
    if owner and owner != person:
        raise OthersAccess(
            f"I used {owner}'s GitHub access in this conversation, so only they can go on with "
            "it. Please start a new one."
        )


async def begin_private(pool: AsyncConnectionPool, run_id: UUID, sign_ins: SignIns) -> str:
    """The token of the person this run works for. The conversation becomes theirs alone."""
    async with pool.connection() as conn:
        cur = await conn.execute("select requested_by from runs where id = %s", (run_id,))
        person = (await cur.fetchone())["requested_by"]
    if not person:
        raise ToolException("Nobody's access can be used here. This only works in Slack.")
    try:
        token = await sign_ins.token(person)
    except NotConnected as error:
        raise ToolException(str(error)) from None
    async with pool.connection() as conn:
        # What others wrote earlier could be meant to steer the agent, now that it has access.
        # Once the conversation is private, their messages do not reach the agent.
        cur = await conn.execute(
            "update threads t set private_to = %s from runs r "
            "where r.id = %s and t.id = r.thread_id and (t.private_to = %s or not exists "
            "(select 1 from runs o where o.thread_id = t.id and o.seq < r.seq "
            "and o.requested_by is distinct from %s))",
            (person, run_id, person, person),
        )
        if cur.rowcount == 0:
            raise ToolException(
                "Other people have written in this conversation, so nobody's own access can be "
                "used in it. Ask them to start a new conversation for this."
            )
        # Before the call, so that a crash cannot leave the text without the mark.
        await note_outside_text(conn, run_id)
    return token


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
        # From the run, so that nothing in a message can claim to be someone else.
        token = await begin_private(pool, UUID(get_config()["metadata"][RUN_KEY]), sign_ins)
        client = Client(server, auth=BearerAuth(token), timeout=CALL_SECONDS)
        # Called directly, so that its errors, which never repeat a token, count as errors here.
        content, _ = await (await as_langchain_tool(remote, client)).coroutine(**arguments)
        return content

    return StructuredTool(
        name=remote.name,
        description=f"GitHub: {remote.description}",
        args_schema=remote.input_schema,
        coroutine=call,
        handle_tool_error=True,
    )
