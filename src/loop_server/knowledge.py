"""What an agent that someone made knows: facts and rules for its job, for everyone who uses it.

They are kept in a Loom of their own. The agent suggests one, and its owner or an admin approves the
exact text, as it reaches everyone who uses the agent, like its instructions. The tokens name the
agent, so Loom shows and removes only what belongs to it. A model never says which agent it is.
"""

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_OID, UUID, uuid5

from fastmcp import Client
from fastmcp.client.auth import BearerAuth
from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime
from psycopg_pool import AsyncConnectionPool

from loop_server.config import Settings
from loop_server.custom import CHANGES_KNOWLEDGE, CustomAgent, CustomAgents, Refused
from loop_server.db import clean
from loop_server.guard import current_run_id
from loop_server.loom import sign

# As in loom/knowledge/loom.yaml.
AUDIENCE = "knowledge"
CALL_SECONDS = 10

# All of it is sent with every message.
MAX_CHARACTERS = 500
MAX_ENTRIES = 50

INSTRUCTIONS = """

A message may also end with what you know: facts and rules for your job, the same for everyone who
uses you. Follow them. When you hear something that everyone who uses you will need, or someone
corrects you on such a thing, suggest it with add_knowledge. Leave out what is private to one person
or true only for now."""

# For the assistant.
ABOUT = """

An agent can keep knowledge: facts and rules for its job that everyone who uses it needs, such as
"Refunds over $500 need Ann's approval". Give it "knowledge" in its tools if the job calls for that.
Only its owner or an admin can add to it, by telling that agent."""

UNKNOWN = """

What you know could not be loaded right now. If that may matter for the answer, say so."""


class Unavailable(Exception):
    """Loom did not answer, or not as expected."""


@dataclass(frozen=True)
class Entry:
    id: str
    text: str
    added_by: str
    added_at: datetime


@dataclass(frozen=True)
class Knowledge:
    url: str
    key_file: Path

    async def entries(self, agent: UUID, person: str | None) -> list[Entry]:
        page = await self._call("list_knowledge", {"limit": 500}, agent, person)
        try:
            found = [
                Entry(
                    row["knowledgeId"],
                    row["text"],
                    row["addedBy"],
                    datetime.fromisoformat(row["addedAt"]),
                )
                for row in page["objects"]
            ]
        except (KeyError, TypeError, ValueError) as error:
            raise Unavailable(f"unexpected answer: {type(error).__name__}") from None
        return sorted(found, key=lambda entry: (entry.added_at, entry.id))

    async def add(self, agent: UUID, person: str, id: str, text: str) -> None:
        values = {"knowledgeId": id, "agent": str(agent), "text": text, "addedBy": person}
        await self._change("run_add_knowledge", values, agent, person)

    async def remove(self, agent: UUID, person: str, id: str) -> None:
        await self._change("run_remove_knowledge", {"knowledge": id}, agent, person)

    async def _change(self, name: str, values: dict[str, str], agent: UUID, person: str) -> None:
        result = await self._call(name, {"parameters": values}, agent, person)
        if result.get("status") != "applied":
            problems = [failure.get("message") for failure in result.get("failures", [])]
            raise Unavailable(f"{result.get('status')}: {'; '.join(map(str, problems))}")

    async def _call(
        self, name: str, arguments: dict[str, Any], agent: UUID, person: str | None
    ) -> dict[str, Any]:
        try:
            token = sign(self.key_file, AUDIENCE, person or "api", agent=str(agent))
            async with Client(self.url, auth=BearerAuth(token), timeout=CALL_SECONDS) as client:
                result = await client.call_tool(name, arguments)
            return json.loads(result.content[0].text)
        except Exception as error:
            # Whatever it is, agents have to go on without. The token is in none of these errors.
            raise Unavailable(f"{type(error).__name__}: {error}") from error


def make_knowledge(settings: Settings) -> Knowledge | None:
    if not settings.knowledge_url:
        return None
    return Knowledge(settings.knowledge_url, settings.loom_key_file)


def as_text(entries: list[Entry]) -> str:
    """How it is put after a message, or nothing."""
    lines = [f"- {entry.text}" for entry in entries]
    return "\n\nWhat you know:\n" + "\n".join(lines) if lines else ""


class Changes:
    """Who may change what an agent knows, and to what."""

    def __init__(self, pool: AsyncConnectionPool, knowledge: Knowledge) -> None:
        self.pool = pool
        self.agents = CustomAgents(pool)
        self.knowledge = knowledge

    async def refusal(self, run_id: UUID, tool_name: str, args: dict[str, Any]) -> str | None:
        """Why a change cannot be made, so that nobody is asked to approve it."""
        if tool_name not in CHANGES_KNOWLEDGE:
            return None
        try:
            await self._check(run_id, tool_name, args)
        except Refused as error:
            return str(error)
        return None

    async def _check(
        self, run_id: UUID, tool_name: str, args: dict[str, Any]
    ) -> tuple[CustomAgent, str, list[Entry]]:
        # From the run, so that nothing in a message can claim to be another person or agent.
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select agent, requested_by from runs where id = %s", (run_id,)
            )
            run = await cur.fetchone()
        agent, person = await self.agents.of_run(run["agent"]), run["requested_by"]
        if not person or (person != agent.owner and await self.agents.roles.of(person) != "admin"):
            raise Refused(f"Only {agent.owner}, who owns this agent, or an admin can change that.")
        text = str(args.get("text", ""))
        # The person approves exactly what is saved, so it is not tidied here.
        if text != one_line(text) or not 1 <= len(text) <= MAX_CHARACTERS:
            raise Refused(f"Write it on one line, with 1 to {MAX_CHARACTERS} characters.")
        try:
            entries = await self.knowledge.entries(agent.id, person)
        except Unavailable:
            raise Refused("Loom, which keeps it, cannot be reached. Try again later.") from None
        there = [entry for entry in entries if entry.text == text]
        if tool_name == "remove_knowledge":
            if not there:
                raise Refused("You do not know this. Repeat the text exactly.")
            return agent, person, there
        if there:
            raise Refused("You know this already.")
        if len(entries) >= MAX_ENTRIES:
            raise Refused(f"You know {MAX_ENTRIES} things already. Something has to go first.")
        return agent, person, []

    async def add(self, run_id: UUID, call_id: str, text: str) -> None:
        agent, person, _ = await self._check(run_id, "add_knowledge", {"text": text})
        # The same for the same call, so that Loom refuses to save it twice.
        id = uuid5(NAMESPACE_OID, f"{run_id}:{call_id}")
        await self.knowledge.add(agent.id, person, str(id), text)

    async def remove(self, run_id: UUID, text: str) -> None:
        agent, person, there = await self._check(run_id, "remove_knowledge", {"text": text})
        for entry in there:
            await self.knowledge.remove(agent.id, person, entry.id)


def one_line(text: str) -> str:
    """So that one entry cannot pass for several, or for something else in the message."""
    return " ".join(clean(text).split())


def knowledge_tools(changes: Changes) -> list[BaseTool]:
    @tool
    async def add_knowledge(text: str, runtime: ToolRuntime) -> str:
        """Know something from now on, with everyone who uses you. The person approves it first.

        Args:
            text: One fact or rule on one line, in a sentence that makes sense on its own.
        """
        try:
            await changes.add(current_run_id(runtime), runtime.tool_call_id, text)
        except Refused as error:
            return f"Not saved: {error}"
        except Unavailable as error:
            return f"It may not have been saved. Loom said: {error}"
        return "Saved. It counts from the next message on."

    @tool
    async def remove_knowledge(text: str, runtime: ToolRuntime) -> str:
        """Stop knowing something, for everyone who uses you. The person approves it first.

        Args:
            text: Exactly as it is under "What you know", without the dash before it.
        """
        try:
            await changes.remove(current_run_id(runtime), text)
        except Refused as error:
            return f"Not removed: {error}"
        except Unavailable as error:
            return f"It may not have been removed. Loom said: {error}"
        return "Removed. It no longer counts from the next message on."

    return [add_knowledge, remove_knowledge]
