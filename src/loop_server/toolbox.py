"""The tools that loop brings, and how agents may use them.

They follow the same rules as those of connections (connections.py): an admin sets each one to ask,
to run at once or to always run at once, or switches it off. Together, both make one list. An agent
is given a whole set by its name, such as "loom", or one tool of it, such as "loom:get_customer".

A few always ask, whatever an admin wants, as nobody but the person can know if a change is right.
"""

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from psycopg_pool import AsyncConnectionPool

from loop_server.connections import ACCESS, MODES
from loop_server.guard import Access
from loop_server.loom import Loom
from loop_server.services import CHANGE_PREFIX, LOOM_PREFIX, service_of
from loop_server.wording import label

OFF = "off"
CHANGES_NOTES = {"remember", "forget"}


@dataclass(frozen=True)
class ToolSet:
    """Tools that belong together. An agent can have all of them or some."""

    name: str
    title: str
    # The system that it is listed under.
    group: str
    about: str
    # The same for loop, when it chooses tools for an agent.
    told: str
    # What each tool is for, by its name. Those of Loom depend on its owner.
    tools: Mapping[str, str]
    usual: str = "always"
    # Whether each use needs a yes, which no admin can change.
    is_fixed: bool = False
    # Before the names of its tools, for the model.
    prefix: str = ""
    # The setting without which it does nothing.
    needs: str = ""

    def calls(self, tool: str) -> str:
        """What the model calls it."""
        return self.prefix + tool

    @property
    def modes(self) -> list[str]:
        return ["ask"] if self.is_fixed else list(MODES)


SETS = {
    one.name: one
    for one in (
        ToolSet(
            name="loom",
            title="Look up business data",
            group="Loom",
            about="With the access of the person it works for",
            told="look up business data in Loom, as the person it works for, if the server has it",
            tools={},
            prefix=LOOM_PREFIX,
            needs="loom_url",
        ),
        ToolSet(
            name="loom_changes",
            title="Change business data",
            group="Loom",
            about="Each change waits for a yes to exactly that",
            told="change business data in Loom, each time after a yes to exactly that change",
            tools={},
            is_fixed=True,
            prefix=CHANGE_PREFIX,
            needs="loom_url",
        ),
        ToolSet(
            name="documents",
            title="Search documents",
            group="Documents",
            about="Such as policies and guides",
            told="search the team's documents, such as policies, if the server has them",
            tools={
                "search_documents": "Finds the parts of documents that fit a question",
                "read_document": "Reads on in one document",
            },
            needs="documents_url",
        ),
        ToolSet(
            name="run_python",
            title="Run code",
            group="Files and code",
            about="Python and Bash in a sandbox, and files to download",
            told="calculate and work on data and files with Python and Bash, in a sandbox that "
            "can only fetch packages, and hand over the files it makes",
            tools={
                "run_python": "Runs Python in the sandbox",
                "run_bash": "Runs shell commands in the sandbox",
                "give_files": "Hands over files that it made",
            },
        ),
        ToolSet(
            name="remember",
            title="Save notes",
            group="Notes and knowledge",
            about="About the person it works for",
            told="save a note about the person it works for",
            tools={"remember": "Saves a note about the person it works for"},
            usual="at_once",
        ),
        ToolSet(
            name="forget",
            title="Remove notes",
            group="Notes and knowledge",
            about="About the person it works for",
            told="remove such a note",
            tools={"forget": "Removes a note about the person it works for"},
            usual="at_once",
        ),
        ToolSet(
            name="knowledge",
            title="Keep knowledge",
            group="Notes and knowledge",
            about="Facts and rules for its job, the same for everyone",
            told="keep facts and rules for its job, the same for everyone who uses it",
            tools={
                "add_knowledge": "Adds a fact or a rule",
                "remove_knowledge": "Removes one",
            },
            is_fixed=True,
            needs="knowledge_url",
        ),
        ToolSet(
            name="work_items",
            title="Keep work items",
            group="Work items",
            about="Jobs that stay open until they are really done",
            told="keep a job open over many conversations, with what happened so far",
            tools={
                "open_work_item": "Opens one, or finds the open one for the same job",
                "find_work_items": "Lists them, or shows one with its history",
                "update_work_item": "Writes down what happened and what it waits for",
            },
        ),
        ToolSet(
            name="close_work_items",
            title="Close work items",
            group="Work items",
            about="Each time after a person confirms it",
            told="close such a job, each time after the person confirms that it is done",
            tools={"close_work_item": "Closes one as done or given up"},
            is_fixed=True,
        ),
        ToolSet(
            name="current_time",
            title="Tell the time",
            group="Time",
            about="In any timezone",
            told="the date and time in any timezone",
            tools={"current_time": "Tells the date and time in any timezone"},
        ),
    )
}
# Without those of Loom. The assistant has other tools of its own that begin with "change_".
NAMES = {tool for one in SETS.values() for tool in one.tools}


@dataclass(frozen=True)
class OwnTool:
    """A tool that loop brings, as it may be used now."""

    name: str
    # What the model calls it.
    calls: str
    about: str
    mode: str
    # The admin who chose that, if one did.
    set_by: str = ""
    # What it takes, if whoever runs Loom decides that.
    takes: str = ""
    only_reads: bool = False

    @property
    def title(self) -> str:
        return label(self.name)


class Toolbox:
    def __init__(self, pool: AsyncConnectionPool, loom: Loom | None = None) -> None:
        """loom: whose tools agents can be given one by one. Without it, only all together."""
        self.pool = pool
        self.loom = loom

    async def modes(self) -> dict[str, str]:
        """What admins chose, by what the model calls a tool. See mode_of for the others."""
        return {tool: mode for tool, (mode, _) in (await self._chosen()).items()}

    async def _chosen(self) -> dict[str, tuple[str, str]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("select tool, mode, set_by from tool_modes")
            return {row["tool"]: (row["mode"], row["set_by"]) for row in await cur.fetchall()}

    async def tools(self, name: str) -> list[OwnTool]:
        """Those of one set."""
        return (await self.all())[name]

    async def all(self) -> dict[str, list[OwnTool]]:
        chosen = await self._chosen()
        return {one.name: self._listed(one, chosen) for one in SETS.values()}

    def _listed(self, one: ToolSet, chosen: Mapping[str, tuple[str, str]]) -> list[OwnTool]:
        modes = {tool: mode for tool, (mode, _) in chosen.items()}
        found = []
        for name, about, takes in self._described(one):
            calls = one.calls(name)
            by = chosen[calls][1] if calls in chosen else ""
            only_reads = one.name in ("loom", "documents", "current_time")
            found.append(OwnTool(name, calls, about, mode_of(calls, modes), by, takes, only_reads))
        return found

    def _described(self, one: ToolSet) -> Iterable[tuple[str, str, str]]:
        if not one.name.startswith("loom"):
            return [(name, about, "") for name, about in one.tools.items()]
        if self.loom is None:
            return []
        is_change = one.name == "loom_changes"
        return [
            (
                tool.name.removeprefix("run_") if is_change else tool.name,
                tool.description or "",
                json.dumps(tool.input_schema, ensure_ascii=False, indent=1),
            )
            for tool in (self.loom.changes if is_change else self.loom.reads)
        ]

    def has(self, wanted: str) -> bool:
        """Whether agents can be given this, a set or one of its tools."""
        name, colon, tool = wanted.partition(":")
        if name not in SETS:
            return False
        return not colon or tool in {there for there, _, _ in self._described(SETS[name])}

    async def switch(self, name: str, wanted: Mapping[str, str], person: str) -> None:
        """wanted: the new mode of some tools of this set, which may also be off."""
        async with self.pool.connection() as conn, conn.transaction():
            for tool, mode in wanted.items():
                await conn.execute(
                    "insert into tool_modes (tool, mode, set_by) values (%s, %s, %s) "
                    "on conflict (tool) do update set mode = excluded.mode, "
                    "set_by = excluded.set_by, set_at = now()",
                    (SETS[name].calls(tool), mode, person),
                )


def set_of(calls: str) -> ToolSet | None:
    """The set that a tool is in, by what the model calls it."""
    for one in SETS.values():
        if calls.startswith(one.prefix) if one.prefix else calls in one.tools:
            return one
    return None


def picked(wanted: Iterable[str], name: str, calls: Iterable[str]) -> set[str]:
    """Which tools of a set an agent has. calls: all of them, as the model calls them."""
    some = {one.partition(":")[2] for one in wanted if one.partition(":")[0] == name}
    return {one for one in calls if "" in some or one.removeprefix(SETS[name].prefix) in some}


def mode_of(calls: str, modes: Mapping[str, str]) -> str:
    """How a tool may be used. modes: what admins chose."""
    one = set_of(calls)
    if one is None:
        return "always"
    mode = modes.get(calls, "ask" if one.is_fixed else one.usual)
    return "ask" if one.is_fixed and mode != OFF else mode


def access(
    calls: str,
    is_own: bool,
    trusted: Iterable[str | None] = (),
    modes: Mapping[str, str] | None = None,
) -> Access | None:
    """How an agent may use a tool when it works for someone, or None if it is off.

    is_own: the person approved everything that this agent goes by.
    trusted: the services that this person let this version read with their access before.
    """
    mode = mode_of(calls, modes or {})
    if mode == OFF:
        return None
    # What is the person's own is not for the instructions of someone else to use unasked.
    service = service_of(calls)
    if not is_own and (calls in CHANGES_NOTES or service and service not in trusted):
        return Access.ASK
    return ACCESS[mode]
