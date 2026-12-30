"""Every agent of the server, each with its own instructions and tools."""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph.state import CompiledStateGraph

from loop_server import (
    admin,
    connection_admin,
    connections,
    custom,
    documents,
    edits,
    email,
    goals,
    knowledge,
    loom,
    memory,
    pulls,
    sandbox,
    services,
    skills,
    suggestions,
)
from loop_server.admin import Admin, Rules
from loop_server.agent import ACCESS, FILE_ACCESS, INSTRUCTIONS, build_agent, make_tools
from loop_server.connection_admin import ConnectionAdmin
from loop_server.connections import Connections
from loop_server.custom import CustomAgent, CustomAgents
from loop_server.db import RunQueue
from loop_server.documents import Documents
from loop_server.dreams import INSTRUCTIONS as DREAM_INSTRUCTIONS
from loop_server.dreams import TEAM_INSTRUCTIONS
from loop_server.goals import Goals
from loop_server.guard import Access, connection_of
from loop_server.knowledge import Changes, Knowledge, Unavailable
from loop_server.loom import Loom
from loop_server.models import Models
from loop_server.signin import SignIns
from loop_server.skills import Skills
from loop_server.suggestions import Suggestions
from loop_server.tuning import Tuning, TuningAdmin

log = logging.getLogger(__name__)

GITHUB_INSTRUCTIONS = """

You can read GitHub with the access of the person who asks, and only theirs. If a tool says they
have not connected GitHub, or that access was refused, tell them to send you "connect github". You
cannot connect it for them, and never ask anyone for a password, code or token."""


GMAIL_INSTRUCTIONS = """

Someone who sends you "connect gmail" connects their inbox. You cannot connect it for them. After
that, new email can start an agent of theirs, such as one that drafts replies."""


def build_agents(
    model: BaseChatModel,
    queue: RunQueue,
    sign_ins: SignIns | None = None,
    sandbox_folder: str = "",
    business: Loom | None = None,
    known: Knowledge | None = None,
    written: Documents | None = None,
    shared: Skills | None = None,
    connected: Connections | None = None,
    assistant_skills: Sequence[str] = (),
    models: Models | None = None,
    stand_in: Callable[[Sequence[BaseTool]], list[BaseTool]] | None = None,
) -> dict[str, CompiledStateGraph]:
    """stand_in: gives the assistant GitHub tools that reach nothing, for a test."""
    saver = AsyncPostgresSaver(queue.pool)
    # Without sign-in or the sandbox set up, the assistant would only waste words on their tools.
    ready = stand_in or sign_ins and sign_ins.github
    github = services.github_tools(queue.pool, sign_ins) if ready else []
    if stand_in:
        github = stand_in(github)
    instructions = INSTRUCTIONS
    if sandbox_folder:
        instructions += sandbox.INSTRUCTIONS
    if github:
        instructions += GITHUB_INSTRUCTIONS
    if sign_ins and sign_ins.gmail:
        instructions += GMAIL_INSTRUCTIONS
    if business:
        # Its many tools cost with every message, so only agents made for it get them.
        instructions += loom.INSTRUCTIONS.format(kinds=", ".join(business.kinds))
        if business.changes:
            instructions += edits.ABOUT
    if known:
        instructions += knowledge.ABOUT
    if written:
        instructions += documents.ABOUT
    opening, admins, having = [], None, None
    if shared:
        instructions += skills.ABOUT
        # Admins can change both while this runs. Without a database for skills, as when scoring,
        # only the settings count.
        admins = Admin(queue.pool, shared, assistant_skills) if shared.pool else None
        if admins:
            instructions += admin.ABOUT
        if admins or assistant_skills:
            instructions += skills.INSTRUCTIONS
            having = admins.having if admins else skills.has(shared, assistant_skills)
            opening = [skills.open_tool(having)]
    attach = skills.attach(having) if having else None
    code = sandbox.sandbox_tools(sandbox_folder, queue.pool, attach) if sandbox_folder else []
    connecting = None
    if connected:
        instructions += connection_admin.ABOUT
        connecting = ConnectionAdmin(connected, CustomAgents(queue.pool))
    tuned = TuningAdmin(Tuning(queue.pool), CustomAgents(queue.pool), models) if models else None
    rules = Rules(CustomAgents(queue.pool, shared), admins, connecting, tuned)
    agents = {
        "assistant": build_agent(
            model,
            saver,
            queue,
            [*make_tools(queue.pool, shared, admins, connecting, tuned), *opening, *code, *github],
            {**ACCESS, **services.ACCESS} if github else ACCESS,
            instructions,
            refusal=rules.refusal,
            preview=rules.preview,
            having=having,
        ),
    }
    for name, access, instructions in (
        (memory.LEARNER, memory.LEARN_ACCESS, memory.LEARN_INSTRUCTIONS),
        (memory.TIDIER, memory.TIDY_ACCESS, memory.TIDY_INSTRUCTIONS),
    ):
        tools = memory.note_tools(memory.Memory(queue.pool))
        tools = [tool for tool in tools if tool.name in access]
        agents[name] = build_agent(model, saver, queue, tools, access, instructions)
    tools = suggestions.suggestion_tools(Suggestions(queue.pool, admins, known))
    for name, access, instructions in (
        (memory.DREAMER, suggestions.ACCESS, DREAM_INSTRUCTIONS),
        (memory.TEAM_DREAMER, suggestions.TEAM_ACCESS, TEAM_INSTRUCTIONS),
    ):
        some = [tool for tool in tools if tool.name in access]
        agents[name] = build_agent(model, saver, queue, some, access, instructions)
    agents[memory.GOAL_CHECKER] = build_agent(
        model, saver, queue, goals.goal_tools(Goals(queue.pool)), goals.ACCESS, goals.INSTRUCTIONS
    )
    return agents


@dataclass(frozen=True)
class Built:
    """An agent that someone made, as it works for one person."""

    graph: CompiledStateGraph
    # Whether that person approved everything it goes by.
    is_own: bool = False
    # What it knows and its skills, to be put after the message.
    knows: str = ""
    without_notes: bool = False


def _instructions(agent: CustomAgent) -> str:
    """What always holds for an agent that is started in this way, and then its job."""
    if agent.watches_inbox:
        text = email.INSTRUCTIONS
    else:
        text = pulls.INSTRUCTIONS if agent.watches else custom.INSTRUCTIONS
        if agent.watches and agent.cron:
            text += pulls.SCHEDULED
    return text.format(name=agent.name, job=agent.instructions)


class CustomBuilder:
    """Builds the agents that people made, from what the database says about them."""

    # Whether what others added to an agent makes it ask more often.
    is_wary = True

    def __init__(
        self,
        model: BaseChatModel,
        queue: RunQueue,
        sign_ins: SignIns | None = None,
        sandbox_folder: str = "",
        business: Loom | None = None,
        known: Knowledge | None = None,
        written: Documents | None = None,
        shared: Skills | None = None,
        connected: Connections | None = None,
    ) -> None:
        self.model = model
        self.queue = queue
        self.sandbox_folder = sandbox_folder
        self.agents = CustomAgents(queue.pool)
        self.tools = {tool.name: [tool] for tool in make_tools(queue.pool)}
        self.tools["run_python"] = sandbox.sandbox_tools(sandbox_folder, queue.pool)
        self.tools["github"] = services.github_tools(queue.pool, sign_ins)
        self.tools["loom"] = loom.loom_tools(queue.pool, business) if business else []
        self.edits = edits.Edits(queue, business) if business else None
        self.tools["loom_changes"] = edits.edit_tools(self.edits) if self.edits else []
        self.tools["documents"] = documents.document_tools(queue.pool, written) if written else []
        self.known = known
        self.shared = shared
        self.connected = connected
        self.changes = Changes(queue.pool, known) if known else None
        self.tools["knowledge"] = knowledge.knowledge_tools(self.changes) if self.changes else []

    async def _preview(
        self, run_id: UUID, tool_name: str, args: dict[str, Any]
    ) -> dict[str, Any] | None:
        if self.connected and connection_of(tool_name):
            return await self.connected.preview(run_id, tool_name, args)
        return await self.edits.preview(run_id, tool_name, args) if self.edits else None

    async def _agent(self, key: str, person: str | None) -> CustomAgent:
        return await self.agents.of_run(key)

    async def build(
        self,
        key: str,
        person: str | None,
        model: BaseChatModel | None = None,
        with_files: bool = False,
    ) -> Built:
        """The agent, with the access it has when it works for this person.

        model: one that an admin chose for it.
        with_files: whether files came with a message, so that it needs something to open them with.
        """
        agent = await self._agent(key, person)
        # Only from the list for custom agents, whatever the database says.
        chosen = agent.tools
        names = [name for name in chosen if name in custom.TOOLS]
        tools = [tool for name in names for tool in self.tools[name]]
        instructions = _instructions(agent)
        if agent.reads_strangers and chosen:
            instructions += custom.STRANGERS_TOOLS
        if self.tools["documents"] and "documents" in names:
            instructions += documents.INSTRUCTIONS
        if self.tools["loom_changes"] and "loom_changes" in names:
            instructions += edits.INSTRUCTIONS
        is_own, trusted, entries = agent.is_own(person), set(), []
        if self.known and "knowledge" in names:
            instructions += knowledge.INSTRUCTIONS
            try:
                entries = await self.known.entries(agent.id, person)
            except Unavailable as error:
                log.warning("agent %s: could not load what it knows: %s", agent.name, error)
                entries = None
        now = await self.shared.current() if self.shared and agent.skills else None
        having = skills.has(now, agent.skills) if now else None
        # A skill that another admin wrote steers it as well. Those in the folder come from whoever
        # runs the server.
        written = [found for name in agent.skills if now and (found := now.by_admin(name))]
        others = [one.created_at for one in written if self.is_wary and one.saved_by != person]
        if entries is None:
            # An earlier attempt at this run may have loaded something, and nobody knows from whom.
            is_own, knows = False, knowledge.UNKNOWN
        else:
            # What someone else added steers it like instructions, so it counts like a new version.
            others += [one.added_at for one in entries if self.is_wary and one.added_by != person]
            is_own, knows = is_own and not others, knowledge.as_text(entries)
            trusted = await self.agents.trusted_with(key, person, max(others, default=None))
        if now:
            instructions += skills.INSTRUCTIONS
            if agent.reads_strangers:
                instructions += skills.STRANGERS
            tools.append(skills.open_tool(having))
            knows += now.as_text(agent.skills)
        # A file needs the sandbox, whether it is a skill's or came with a message. The sandbox
        # reaches only packages. But where strangers start the agent, only an admin gives it tools.
        brings = with_files or (now and now.bring_code(agent.skills))
        brings = brings and self.sandbox_folder and not agent.reads_strangers
        if "run_python" in names or brings:
            code = sandbox.sandbox_tools(
                self.sandbox_folder, self.queue.pool, skills.attach(having) if having else None
            )
            tools = [tool for tool in tools if tool.name not in sandbox.ACCESS] + code
        allowed = {tool.name: custom.access(tool.name, is_own, trusted) for tool in tools}
        connected = await self.connected.tools_for(chosen) if self.connected else []
        if connected:
            instructions += connections.INSTRUCTIONS
        for tool, usual in connected:
            tools.append(tool)
            allowed[tool.name] = usual if is_own or tool.name in trusted else Access.ASK
        if tools or with_files or not agent.reads_strangers:
            # Long answers of tools, and what comes with a skill or a message, are kept as files.
            allowed |= FILE_ACCESS
        if agent.watches_inbox:
            tools += email.email_tools(self.queue)
            allowed |= email.ACCESS
            # Its drafts are for them alone, so they can go by their notes in any case.
            is_own = agent.is_own(person)
        graph = build_agent(
            model or self.model,
            AsyncPostgresSaver(self.queue.pool),
            self.queue,
            tools,
            allowed,
            instructions,
            refusal=self.changes and self.changes.refusal,
            preview=self._preview,
            having=having,
        )
        return Built(graph, is_own, knows, agent.without_notes)
