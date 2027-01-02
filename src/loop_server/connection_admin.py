"""What admins do with connections by asking loop: add and remove them, and switch on their tools.

Before a tool is switched on, the admin sees all that agents will be told about it, word for word.
Exactly that is saved.
"""

import json
import re
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime
from mcp.types import Tool

from loop_server.connections import (
    MODES,
    NAME,
    WHAT_IT_FINDS,
    Approved,
    Connection,
    Connections,
    Unreachable,
    is_of,
    is_usable,
    kept,
)
from loop_server.custom import By, CustomAgents, Refused
from loop_server.db import RunQueue, clean, note_outside_text
from loop_server.guard import Access, NotPossible, current_run_id
from loop_server.oauth import Failed
from loop_server.signin import GITHUB, NotConnected
from loop_server.toolbox import OFF, SETS, OwnTool
from loop_server.wording import changed_lines, value

ACCESS = {
    "list_connections": Access.ALLOW,
    "show_connection": Access.ALLOW,
    "add_connection": Access.ASK,
    "remove_connection": Access.ASK,
    "switch_connection_tools": Access.ASK,
}
CHANGES = {name for name, access in ACCESS.items() if access is Access.ASK}

# So that all of it fits into the question in Slack.
MAX_SHOWN = 24_000
# Of a tool that is off, in a list.
SHOWN_CHARACTERS = 200
RESERVED = {*SETS, "github", "gmail", "outlook", "loop"}

# For the assistant.
ABOUT = """

All tools that agents can have are in list_connections: those of connected systems, such as github,
and those of loop itself, such as run_python. An admin chooses with switch_connection_tools how
each one may be used. That is the same for all of them, but the tools that change business data or
an agent's knowledge always ask.

Admins can connect other systems that have an MCP server, with add_connection. Use the address they
give, or look for the official one if you can, and never guess it. All its tools are off at first.
An admin connects their own account, looks at the tools with show_connection, and chooses which ones
to switch on. They see each one in full and approve it, so do not ask for a yes yourself. Then an
agent can be given the connection by its name, like a tool. You cannot use such tools yourself: ask
an agent that has them. People connect their own account by sending "connect" and the name, as in
"connect linear". You cannot do that for them, and nobody should ever send you a password or key."""

WARNINGS = {
    "at_once": "The service does not say that this only reads. Set like this, it could change "
    "things without asking.",
    "always": "It runs without asking even after the agent read what strangers wrote, which could "
    "talk it into misusing this.",
}


class ConnectionAdmin:
    def __init__(self, connections: Connections, agents: CustomAgents) -> None:
        self.connections = connections
        self.agents = agents

    async def refusal(self, by: By, tool_name: str, args: dict[str, Any]) -> str | None:
        try:
            await self._check(by, tool_name, args)
        except Refused as error:
            return str(error)
        return None

    async def _check(
        self, by: By, tool_name: str, args: dict[str, Any]
    ) -> tuple[str, Connection | None]:
        """Who asks, if they may, and for which connection."""
        person = await self.agents.person_of(by)
        if await self.agents.roles.of(person) != "admin":
            raise Refused(await self.agents.who_can("Only an admin can change connections."))
        name = str(args.get("name", ""))
        if name in SETS and tool_name != "add_connection":
            if tool_name == "remove_connection":
                raise Refused("That is a part of loop. Its tools can be switched off instead.")
            await self._check_own(name, _wanted(args))
            return person, None
        there = await self.connections.named(name)
        if tool_name != "add_connection":
            if there is None:
                raise Refused(f"There is no connection {name}.")
            if tool_name == "switch_connection_tools":
                _wanted(args)
            elif there.sign_in == GITHUB:
                raise Refused("GitHub came with loop. Its tools can be switched off instead.")
            return person, there
        if not re.fullmatch(NAME, name):
            raise Refused("A name has 2 to 20 lower-case letters and digits.")
        if there or name in RESERVED:
            raise Refused("That name is taken. Choose another one.")
        if not is_usable(str(args.get("url", "")), self.connections.internal):
            raise Refused(
                "The address has to begin with https://, without a password in it. Whoever runs "
                "this server can allow others with LOOP_INTERNAL_HOSTS."
            )
        site = args.get("links_to")
        if site and site != WHAT_IT_FINDS and not re.fullmatch(r"([a-z0-9-]+\.)+[a-z]{2,}", site):
            raise Refused('links_to has to be the name of one site, such as "linear.app", or "*".')
        return person, None

    async def _check_own(self, name: str, wanted: dict[str, str | None]) -> None:
        """Tools that loop brings."""
        there = {one.name for one in await self.agents.toolbox.tools(name)}
        for one, mode in wanted.items():
            if one not in there:
                known = ", ".join(sorted(there)) or "none"
                raise Refused(f"{name} has no tool {one}. There are: {known}")
            if mode and mode not in SETS[name].modes:
                raise Refused(f"{one} asks each time, whoever uses it. It can only be off.")

    async def _switching_own(self, name: str, wanted: dict[str, str | None]) -> str:
        before = {one.name: one for one in await self.agents.toolbox.tools(name)}
        shown = [f"{SETS[name].title} ({name}), a part of loop"]
        for one, mode in wanted.items():
            now = MODES.get(before[one].mode, OFF)
            shown.append(f"{value(one)}: {MODES[mode] if mode else OFF} (it was: {now})")
            if mode and (warning := own_warning(before[one], mode)):
                shown.append(f"Careful: {warning}")
        return "\n".join(shown)

    async def preview(self, by: By, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            person, connection = await self._check(by, tool_name, args)
            if tool_name == "add_connection":
                return {"text": _about_adding(args)}
            if connection is None:
                name = args["name"]
                text = await self._switching_own(name, _wanted(args))
                return {"text": f"{text}\n\n{await self._who_has(name)}", "own": name}
            if tool_name == "remove_connection":
                text = (
                    f"{connection.name}, {connection.url}\nIts tools and everyone's sign-ins for "
                    f"it are gone then.\n\n{await self._who_has(connection.name)}"
                )
                return {"text": text, "id": str(connection.id)}
            text, tools = await self._switching(connection, person, args)
        except Refused as error:
            raise NotPossible(str(error)) from None
        text += f"\n\n{await self._who_has(connection.name)}"
        if len(text) > MAX_SHOWN:
            raise NotPossible(
                "These tools have too much text for one question. Switch on fewer at a time."
            )
        return {"text": text, "id": str(connection.id), "tools": tools}

    async def _switching(
        self, connection: Connection, person: str, args: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """What to show, and what to save if they approve that."""
        wanted = _wanted(args)
        before = {one.name: one for one in await self.connections.approved(connection)}
        offered = {}
        if any(wanted.values()):
            offered = await self.offered(connection, person)
        shown, tools = [f"{connection.name}, {connection.url}"], {}
        for name, mode in wanted.items():
            if mode is None:
                if name not in before:
                    raise Refused(f"{name} is not on.")
                shown.append(f"{value(name)}: off")
                tools[name] = None
                continue
            if name not in offered:
                there = ", ".join(sorted(offered)) or "none"
                raise Refused(f"{connection.name} has no tool {name}. There are: {there}")
            shown.append(_about_tool(offered[name], mode, before.get(name)))
            tools[name] = {"tool": kept(offered[name]), "mode": mode}
        return "\n\n".join(shown), tools

    async def offered(self, connection: Connection, person: str) -> dict[str, Tool]:
        try:
            return await self.connections.offered(connection, person)
        except (NotConnected, Unreachable) as error:
            raise Refused(str(error)) from None

    async def _who_has(self, name: str) -> str:
        found = [
            agent.name
            for agent in await self.agents.all()
            if any(is_of(one, name) for one in agent.tools)
        ]
        return f"Agents that have it: {', '.join(found) or 'none yet'}"

    async def make(self, run_id: UUID, call_id: str, tool_name: str, args: dict[str, Any]) -> str:
        """Make a change that was approved. The guard calls this once at most."""
        shown = await RunQueue(self.connections.pool).preview_of(run_id, call_id)
        return await self.change(run_id, tool_name, args, shown)

    async def change(self, by: By, tool_name: str, args: dict[str, Any], shown: Any) -> str:
        """shown: what preview() told when the person said yes."""
        person, connection = await self._check(by, tool_name, args)
        if tool_name == "add_connection":
            try:
                made = await self.connections.add(
                    args["name"], args["url"], args.get("links_to"), person
                )
            except Failed as error:
                raise Refused(str(error)) from None
            return _what_next(made)
        if connection is None:
            wanted = {one: mode or OFF for one, mode in _wanted(args).items()}
            await self.agents.toolbox.switch(args["name"], wanted, person)
            return "Saved. It counts from the next message on."
        if shown.get("id") != str(connection.id):
            raise Refused("It was changed since they were asked. Look at it again.")
        if tool_name == "remove_connection":
            await self.connections.remove(connection)
            return "Removed."
        await self.connections.switch(connection, shown["tools"], person)
        return "Saved. It counts from the next message on."

    async def show(self, run_id: UUID, name: str) -> str:
        if name in SETS:
            lines = [f"{name}: {SETS[name].told}. A part of loop"]
            lines += [
                f"- {one.name} ({MODES.get(one.mode, OFF)}): {_short(one.about)}"
                for one in await self.agents.toolbox.tools(name)
            ]
            return "\n".join(lines)
        connection = await self.connections.named(name)
        if connection is None:
            raise Refused(f"There is no connection {name}.")
        on = await self.connections.approved(connection)
        shown = [_describe(connection)]
        shown += [
            f"- {one.name} ({MODES[one.mode]}, set by {one.set_by}): "
            f"{_short(one.tool.get('description'))}"
            + (" CHANGED by the service, so off until switched on again" if one.changed_to else "")
            for one in on
        ] or ["No tools are on."]
        person = await self.agents.person_of(run_id)
        async with self.connections.pool.connection() as conn:
            # An admin approved the tools that are on. The others are the service's own words.
            await note_outside_text(conn, run_id)
        if person and await self.agents.roles.of(person) == "admin":
            try:
                offered = await self.offered(connection, person)
            except Refused as error:
                return "\n".join([*shown, f"The tools that are off are not known: {error}"])
            off = [one for name, one in offered.items() if name not in {t.name for t in on}]
            shown.append("Off:" if off else "None are off.")
            shown += [f"- {one.name}{_hint(one)}: {_short(one.description)}" for one in off]
        return "\n".join(shown)


def _wanted(args: dict[str, Any]) -> dict[str, str | None]:
    """Each tool with its new mode, or None for off."""
    found: dict[str, str | None] = {}
    for mode in (*MODES, None):
        for name in args.get(mode or "off") or []:
            if name in found:
                raise Refused(f"{name} is there twice.")
            found[name] = mode
    if not found:
        raise Refused("Name the tools to switch on or off.")
    return found


def _about_adding(args: dict[str, Any]) -> str:
    text = (
        f"New connection {args['name']}\nAddress: {args['url']}\n\nloop then contacts it. "
        "Agents that have it send it what their work needs, so only connect a service you trust. "
        "All its tools are off until you switch them on."
    )
    if args.get("links_to") == WHAT_IT_FINDS:
        text += (
            "\nLinks to the pages that it finds stay in answers, wherever they lead. Choose this "
            "only for a search service."
        )
    elif site := args.get("links_to"):
        text += f"\nLinks to https://{site} stay in answers."
    return text


def _about_tool(offered: Tool, mode: str, before: Approved | None) -> str:
    new = kept(offered)
    parts = [f"{value(offered.name)}: {MODES[mode]}{_hint(offered)}"]
    if mode != "ask" and (warning := _warning(offered, mode)):
        parts.append(f"Careful: {warning}")
    if before and before.tool == new:
        was = "as before" if before.mode == mode else f"it was: {MODES[before.mode]}"
        parts.append(f"What agents are told about it stays the same, and {was}.")
        return "\n".join(parts)
    text = _in_full(new)
    if before:
        parts += ["What agents are told changes (- goes, + is new):"]
        parts += changed_lines(_in_full(before.tool), text)
    else:
        parts += [f"> {line}" for line in text.splitlines()]
    return "\n".join(parts)


def _in_full(told: dict[str, Any]) -> str:
    inputs = json.dumps(told["inputSchema"], ensure_ascii=False, indent=1)
    return f"{told.get('description') or 'No description'}\nWhat it takes: {inputs}"


def _only_reads(offered: Tool) -> bool:
    return bool(offered.annotations and offered.annotations.read_only_hint)


def _hint(offered: Tool) -> str:
    return " (the service says that it only reads)" if _only_reads(offered) else ""


def _warning(offered: Tool, mode: str) -> str:
    found = [] if _only_reads(offered) else [WARNINGS["at_once"]]
    return " ".join([*found, *([WARNINGS["always"]] if mode == "always" else [])])


def own_warning(own: OwnTool, mode: str) -> str:
    """What an admin should know before a tool that loop brings may be used like this."""
    return WARNINGS["always"] if mode == "always" and not own.only_reads else ""


def _short(text: str | None) -> str:
    line = " ".join((text or "no description").split())
    return line if len(line) <= SHOWN_CHARACTERS else f"{line[:SHOWN_CHARACTERS]}…"


SIGN_INS = {
    "none": "needs no sign-in",
    "github": 'each person signs in, with "connect {name}"',
    "account": 'each person signs in, with "connect {name}"',
    "key": 'each person gives their own key in a form, after "connect {name}"',
}


def _describe(connection: Connection) -> str:
    how = SIGN_INS[connection.sign_in].format(name=connection.name)
    return f"{connection.name}: {connection.url}, {how}, added by {connection.added_by}"


def _what_next(made: Connection) -> str:
    first = (
        ""
        if made.sign_in == "none"
        else f'First they connect their own account by sending the message "connect {made.name}". '
    )
    return f"Added. {_describe(made)}. {first}Then you can show them its tools, all off now."


def connection_tools(admin: ConnectionAdmin) -> list[BaseTool]:
    async def make(runtime: ToolRuntime, tool_name: str, args: dict[str, Any]) -> str:
        try:
            run_id = current_run_id(runtime)
            return clean(await admin.make(run_id, runtime.tool_call_id, tool_name, args))
        except Refused as error:
            return f"Not done: {error}"

    @tool
    async def list_connections() -> str:
        """List all tools that agents can be given: those of systems that are connected, and those
        that loop brings."""
        lines = []
        for name, tools in (await admin.agents.toolbox.all()).items():
            on = [one.name for one in tools if one.mode != OFF]
            lines.append(f"- {name}: {SETS[name].told}. Tools on: {', '.join(on) or 'none'}")
        for connection in await admin.connections.all():
            on = [one.name for one in await admin.connections.approved(connection)]
            lines.append(f"- {_describe(connection)}. Tools on: {', '.join(on) or 'none'}")
        return "\n".join(lines)

    @tool
    async def show_connection(name: str, runtime: ToolRuntime) -> str:
        """Show the tools of one entry of list_connections that are on, and how each may be used.
        Admins also see those that are off."""
        try:
            return clean(await admin.show(current_run_id(runtime), name))
        except Refused as error:
            return str(error)

    @tool
    async def add_connection(
        name: str, url: str, runtime: ToolRuntime, links_to: str | None = None
    ) -> str:
        """Connect a system that has an MCP server. Only admins can, and they approve it.

        Args:
            name: Short, lower-case letters and digits, such as "linear".
            url: The address of its MCP server, such as "https://mcp.linear.app/mcp".
            links_to: The site its links lead to, such as "linear.app". Links to others are taken
                out of answers, as they could carry data away. For a service that searches the web,
                "*" keeps the links to the pages that it finds, and only those.
        """
        args = {"name": name, "url": url, "links_to": links_to}
        return await make(runtime, "add_connection", args)

    @tool
    async def remove_connection(name: str, runtime: ToolRuntime) -> str:
        """Remove a connection for everyone. Only admins can, and they approve it."""
        return await make(runtime, "remove_connection", {"name": name})

    @tool
    async def switch_connection_tools(
        name: str,
        runtime: ToolRuntime,
        ask: Sequence[str] = (),
        at_once: Sequence[str] = (),
        always: Sequence[str] = (),
        off: Sequence[str] = (),
    ) -> str:
        """Switch tools on or off, change how they may be used, or switch them on again after the
        service changed them. Only admins can, and they approve it. Tools that you do not name stay
        as they are.

        Args:
            name: The entry of list_connections that they belong to, such as "github" or "loom".
            ask: Tools that ask the person before each use. The right choice unless they want
                something else, above all for tools that change something.
            at_once: Tools that run without asking, for those that only read. They still ask once
                the agent has read text from elsewhere.
            always: Tools that never ask, not even then. Only if they say so.
            off: Tools to switch off.
        """
        args = {"name": name, "ask": ask, "at_once": at_once, "always": always, "off": off}
        return await make(runtime, "switch_connection_tools", args)

    return [
        list_connections,
        show_connection,
        add_connection,
        remove_connection,
        switch_connection_tools,
    ]
