"""Changes that loop suggests by itself, and makes only after the person approved them.

They go through the same checks as a change that someone asks for: who may make it, what they get to
see, and whether something else changed meanwhile.
"""

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime
from psycopg import AsyncConnection
from psycopg.rows import class_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from loop_server.admin import Admin
from loop_server.custom import CustomAgent, CustomAgents, Refused
from loop_server.db import clean, columns
from loop_server.guard import Access, NotPossible, current_run_id
from loop_server.knowledge import Changes, Knowledge, Unavailable, one_line
from loop_server.manage import to_save, what_changes
from loop_server.memory import MAX_CHARACTERS, TEAM_DREAMER, BadNote, Memory
from loop_server.skills import BadSkill, Skill

log = logging.getLogger(__name__)

ACCESS = {
    "read_agent": Access.ALLOW,
    "read_skill": Access.ALLOW,
    # They only write down what the person is asked about later.
    "suggest_note": Access.ALLOW,
    "suggest_agent_change": Access.ALLOW,
    "suggest_knowledge": Access.ALLOW,
    "suggest_skill_change": Access.ALLOW,
    "suggest_new_skill": Access.ALLOW,
    "suggest_loop_change": Access.ALLOW,
    "tell_admins": Access.ALLOW,
}
# For the one that works for an admin with what others ran into.
TEAM_ACCESS = {
    name: access for name, access in ACCESS.items() if name not in ("suggest_note", "tell_admins")
}

# For one night.
MOST = 3
# All of a night goes into one message, and nobody should approve what they cannot read in full.
MAX_SHOWN = 6_000
MAX_WHY = 300
MAX_FINDING = 500
# After so many days, silence counts as a no.
DAYS = 7
# Saving takes seconds. After so many minutes, whoever did it was cut off.
CUT_OFF_MINUTES = 5
MOST_LISTED = 50

UNKNOWN = "I was interrupted while saving it, so it may or may not have been saved."


# What each kind is called, by loop itself.
SUGGESTED = {
    "note": "Remember this about you",
    "agent": "Change the agent {name}, for everyone who uses it",
    "skill": "Save the skill {name}, for every agent that has it",
    "loop": "Change what I do for everyone",
    "knowledge": "Have the agent {name} know this, for everyone who uses it",
}


@dataclass(frozen=True)
class Suggestion:
    id: UUID
    run_id: UUID
    person: str
    kind: str
    target: str
    args: dict[str, Any]
    shown: str
    version: str
    why: str
    # The message behind it. None if it comes from what others ran into.
    source: UUID | None
    link: str | None
    status: str
    result: str | None
    created_at: datetime


SUGGESTION = columns(Suggestion)


@dataclass(frozen=True)
class Made(Suggestion):
    """A suggestion as its page shows it: with where the message behind it is, and the last news."""

    thread_id: UUID | None
    decided_at: datetime | None


@dataclass(frozen=True)
class Finding:
    about: str
    text: str
    created_at: datetime


@dataclass(frozen=True)
class Change:
    """What would be saved, as the person gets to see it."""

    kind: str
    target: str
    args: dict[str, Any]
    shown: str
    version: str = ""


async def of_night(conn: AsyncConnection, run_id: UUID) -> list[Suggestion]:
    """All that was suggested in one night, which is one message in Slack."""
    cur = conn.cursor(row_factory=class_row(Suggestion))
    await cur.execute(
        f"select {SUGGESTION} from suggestions where run_id = %s order by seq", (run_id,)
    )
    return await cur.fetchall()


async def made_for(pool: AsyncConnectionPool, person: str) -> list[Made]:
    """What was suggested to this person, the newest first."""
    async with pool.connection() as conn:
        cur = conn.cursor(row_factory=class_row(Made))
        await cur.execute(
            f"select {columns(Suggestion, 's.')}, s.decided_at, m.thread_id from suggestions s "
            "join runs r on r.id = s.run_id left join runs m on m.id = s.source "
            # Until the night's work is done, there may be more of it to come.
            "where s.person = %s and r.finished_at is not null order by s.seq desc limit %s",
            (person, MOST_LISTED),
        )
        return await cur.fetchall()


async def findings(pool: AsyncConnectionPool) -> list[Finding]:
    """What people ran into with something shared, for admins."""
    async with pool.connection() as conn:
        cur = conn.cursor(row_factory=class_row(Finding))
        await cur.execute(
            "select about, text, created_at from findings order by seq desc limit %s",
            (MOST_LISTED,),
        )
        return await cur.fetchall()


async def decide(pool: AsyncConnectionPool, id: UUID, person: str | None, approve: bool) -> bool:
    """Record the person's answer, once. False if it is not theirs to give."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "update suggestions set decided_at = now(), is_shown = false, status = %s "
            "where id = %s and person = %s and status = 'waiting'",
            ("approved" if approve else "declined", id, person),
        )
        if cur.rowcount:
            return True
        # Shows how things are now, in case the message is behind.
        cur = await conn.execute(
            "update suggestions set is_shown = false where id = %s and person = %s", (id, person)
        )
        return bool(cur.rowcount)


async def expire(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "update suggestions set status = 'expired', is_shown = ts is null "
            "where status = 'waiting' and created_at < now() - make_interval(days => %s)",
            (DAYS,),
        )


class Suggestions:
    def __init__(
        self,
        pool: AsyncConnectionPool,
        admin: Admin | None = None,
        knowledge: Knowledge | None = None,
    ) -> None:
        """admin: only needed for skills, and knowledge for what agents know."""
        self.pool = pool
        self.admin = admin
        self.agents = admin.agents if admin else CustomAgents(pool)
        self.memory = Memory(pool)
        self.changes = Changes(pool, knowledge) if knowledge else None

    async def may_change(self, person: str) -> tuple[list[CustomAgent], list[Skill]]:
        """The agents and skills that this person could change themselves."""
        role = await self.agents.roles.of(person)
        agents = []
        for agent in await self.agents.all():
            if agent.is_shown_to(person) and await self._may(person, agent):
                agents.append(agent)
        skills = []
        if self.admin and role == "admin":
            now = await self.admin.shared.current()
            for name in now.names():
                try:
                    skills.append(now.load(name))
                except BadSkill:
                    continue
        return agents, skills

    async def _may(self, person: str, agent: CustomAgent) -> bool:
        role = await self.agents.roles.of(person)
        if agent.is_from_settings or agent.owner != person:
            return role == "admin"
        # Whoever has an inbox connected needs no role for its agent.
        return agent.built_in is not None or role != "member"

    async def agent(self, person: str, name: str) -> CustomAgent:
        agent = await self.agents.named(name)
        if agent is None or not agent.is_shown_to(person) or not await self._may(person, agent):
            raise Refused(f"There is no agent {name} that they may change.")
        return agent

    async def skill(self, person: str, name: str) -> Skill:
        if self.admin is None or await self.agents.roles.of(person) != "admin":
            raise Refused("Only admins can change skills, and this person is none.")
        try:
            return (await self.admin.shared.current()).load(name)
        except BadSkill as error:
            raise Refused(f"There is no skill {name} that can be changed. {error}") from None

    async def knows(self, person: str, agent: CustomAgent) -> list[str]:
        if self.changes is None or "knowledge" not in agent.tools:
            return []
        try:
            entries = await self.changes.knowledge.entries(agent.id, person)
        except Unavailable:
            raise Refused("What it knows cannot be read right now.") from None
        return [entry.text for entry in entries]

    async def note(self, person: str, text: str, replaces: int | None) -> Change:
        text = one_line(text)
        if not 1 <= len(text) <= MAX_CHARACTERS:
            raise Refused(f"A note has 1 to {MAX_CHARACTERS} characters.")
        notes = await self.memory.notes(person)
        if any(note.text == text for note in notes):
            raise Refused("There is such a note already.")
        shown = text
        if replaces is not None:
            old = next((note for note in notes if note.id == replaces), None)
            if old is None:
                raise Refused("There is no note with that number.")
            shown = f"- {old.text}\n+ {text}"
        return Change("note", "", {"text": text, "replaces": replaces}, shown)

    async def agent_change(self, run_id: UUID, person: str, name: str, instructions: str) -> Change:
        agent = await self.agent(person, name)
        args = {**to_save(agent, person), "instructions": instructions}
        if reason := await self.agents.refusal(run_id, "save_agent", args):
            raise Refused(reason)
        shown = what_changes(agent, "save_agent", args, person)
        if "runs_as" in args:
            shown += f"\n\nIt runs by itself as {args['runs_as']}, who has to agree again first."
        return Change(
            "agent", agent.name, {"instructions": instructions}, shown, str(agent.version)
        )

    async def skill_change(self, run_id: UUID, person: str, args: dict[str, Any]) -> Change:
        if self.admin is None or await self.agents.roles.of(person) != "admin":
            raise Refused("Only admins can change skills, and this person is none.")
        try:
            preview = await self.admin.preview(run_id, "save_skill", args)
        except NotPossible as error:
            raise Refused(str(error)) from None
        return Change("skill", args["name"], args, preview["text"], preview["version"])

    async def loop_change(self, run_id: UUID, wishes: str) -> Change:
        if self.admin is None:
            raise Refused("Nobody can change that on this server.")
        args = {"wishes": wishes}
        try:
            preview = await self.admin.preview(run_id, "change_loop", args)
        except NotPossible as error:
            raise Refused(str(error)) from None
        return Change("loop", "", args, preview["text"], preview["version"])

    async def tell_admins(
        self, run_id: UUID, call_id: str, person: str, about: str, text: str
    ) -> None:
        """Note what this person ran into with something shared. It keeps no name."""
        text = one_line(text)
        if not 1 <= len(text) <= MAX_FINDING:
            raise Refused(f"Describe the problem in 1 to {MAX_FINDING} characters.")
        if await self.agents.roles.of(person) == "admin":
            raise Refused("This person is an admin. Suggest the change to them.")
        if about:
            agent = await self.agents.named(about)
            # Nobody else has to do with somebody's own email agent.
            is_shared = agent is not None and agent.is_shown_to(None)
            skills = (await self.admin.shared.current()).names() if self.admin else []
            if not is_shared and about not in skills:
                raise Refused("There is no such shared agent or skill.")
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("select 1 from runs where id = %s for update", (run_id,))
            cur = await conn.execute("select call_id from findings where run_id = %s", (run_id,))
            there = [row["call_id"] for row in await cur.fetchall()]
            if call_id in there:
                return
            if len(there) >= MOST:
                raise Refused(f"There are {MOST} already, which is all for one day.")
            await conn.execute(
                "insert into findings (id, run_id, call_id, about, text) "
                "values (%s, %s, %s, %s, %s)",
                (uuid4(), run_id, call_id, about, text),
            )

    async def knowledge(self, person: str, name: str, text: str) -> Change:
        agent = await self.agent(person, name)
        if self.changes is None or "knowledge" not in agent.tools:
            raise Refused(f"{name} keeps no knowledge. Change its instructions instead.")
        text = one_line(text)
        await self.changes.check(agent, person, "add_knowledge", {"text": text})
        # What the agent is may change meanwhile, and what it knows would still be right.
        shown = f"{text}\n\nLoom's record of changes keeps the text, also after it is removed."
        return Change("knowledge", agent.name, {"text": text}, shown, str(agent.id))

    async def add(
        self, run_id: UUID, call_id: str, change: Change, why: str, conversation: str
    ) -> None:
        """Write a suggestion down, for the person of this run to be asked in the morning."""
        why = one_line(why)
        if not 1 <= len(why) <= MAX_WHY:
            raise Refused(f'"why" has 1 to {MAX_WHY} characters.')
        if len(change.shown) > MAX_SHOWN:
            raise Refused("This is too long to show it all. Suggest a smaller change.")
        async with self.pool.connection() as conn, conn.transaction():
            # One at a time, for the count.
            cur = await conn.execute(
                "select requested_by as person, agent from runs where id = %s for update", (run_id,)
            )
            run = await cur.fetchone()
            person, source = run["person"], None
            cur = await conn.execute("select call_id from suggestions where run_id = %s", (run_id,))
            there = [row["call_id"] for row in await cur.fetchall()]
            if call_id in there:
                return
            if len(there) >= MOST:
                raise Refused(f"There are {MOST} suggestions already, which is all for one day.")
            if run["agent"] != TEAM_DREAMER:
                cur = await conn.execute(
                    "select id from runs where id::text = %s and requested_by = %s "
                    "and idempotency_key like 'slack:%%'",
                    (conversation.strip("[] ").lower(), person),
                )
                source = await cur.fetchone()
                if source is None:
                    raise Refused("Give the id of the message behind this, as it is in brackets.")
            cur = await conn.execute(
                "select 1 from suggestions where person = %s and kind = %s and target = %s "
                "and args = %s and status <> 'failed'",
                (person, change.kind, change.target, Jsonb(change.args)),
            )
            if await cur.fetchone():
                raise Refused("This was suggested before.")
            await conn.execute(
                "insert into suggestions (id, run_id, call_id, person, kind, target, args, shown, "
                "version, why, source) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    uuid4(),
                    run_id,
                    call_id,
                    person,
                    change.kind,
                    change.target,
                    Jsonb(change.args),
                    clean(change.shown),
                    change.version,
                    why,
                    source and source["id"],
                ),
            )

    async def save_next(self) -> bool:
        """Make one change that a person approved."""
        async with self.pool.connection() as conn:
            await conn.execute(
                "update suggestions set status = 'failed', result = %s, is_shown = false "
                "where status = 'saving' and decided_at < now() - make_interval(mins => %s)",
                (UNKNOWN, CUT_OFF_MINUTES),
            )
            cur = conn.cursor(row_factory=class_row(Suggestion))
            # The time counts from here, as it may have waited for a worker.
            await cur.execute(
                "update suggestions set status = 'saving', decided_at = now() where id = ("
                "select id from suggestions where status = 'approved' order by seq limit 1 "
                f"for update skip locked) returning {SUGGESTION}"
            )
            approved = await cur.fetchone()
        if approved is None:
            return False
        status, result = "failed", None
        try:
            result = await self._save(approved)
            status = "saved"
        except (Refused, BadNote) as error:
            result = str(error)
        except Unavailable as error:
            result = f"It may not have been saved. Loom said: {error}"
        except Exception:
            log.exception("could not save suggestion %s", approved.id)
            result = "Something went wrong, and it may not have been saved."
        async with self.pool.connection() as conn:
            await conn.execute(
                "update suggestions set status = %s, result = %s, is_shown = false where id = %s",
                (status, result, approved.id),
            )
        return True

    async def _save(self, of: Suggestion) -> str | None:
        """What to tell the person besides that it is saved, if there is something."""
        changed = Refused("It was changed since I suggested this, so I left it as it is.")
        if of.kind == "note":
            replaces = of.args["replaces"]
            if replaces and replaces not in [one.id for one in await self.memory.notes(of.person)]:
                raise changed
            await self.memory.add(of.person, of.args["text"], "told", f"suggestion:{of.id}")
            if replaces:
                await self.memory.set_removed(of.person, replaces, True)
        elif of.kind == "agent":
            agent = await self.agent(of.person, of.target)
            if str(agent.version) != of.version:
                raise changed
            args = {**to_save(agent, of.person), **of.args}
            saved = await self.agents.save(of.run_id, args, keeps_channel=True)
            if saved.waits_for:
                return f"It runs by itself again once {saved.waits_for} agrees."
        elif of.kind in ("skill", "loop"):
            if self.admin is None:
                raise Refused("Nobody can change that on this server.")
            name = "save_skill" if of.kind == "skill" else "change_loop"
            await self.admin.save(of.run_id, name, of.args, of.version)
        else:
            agent = await self.agent(of.person, of.target)
            if self.changes is None or str(agent.id) != of.version:
                raise changed
            await self.changes.check(agent, of.person, "add_knowledge", of.args)
            await self.changes.knowledge.add(agent.id, of.person, str(of.id), of.args["text"])
        return None


def edited(text: str, old: str, new: str) -> str:
    """The text with one passage replaced, or with more at its end if there is no old one."""
    if not old:
        return "\n".join(filter(None, (text, new)))
    if text.count(old) != 1:
        raise Refused("old_text has to be in there exactly once, letter for letter.")
    return text.replace(old, new)


def suggestion_tools(suggestions: Suggestions) -> list[BaseTool]:
    """For the agent that rereads conversations. What it calls changes nothing by itself."""

    async def person_of(runtime: ToolRuntime) -> tuple[UUID, str]:
        # From the run itself, so that no conversation can make it work for someone else.
        run_id = current_run_id(runtime)
        person = await suggestions.agents.person_of(run_id)
        if not person:
            raise Refused("There is nobody to suggest this to.")
        return run_id, person

    async def add(runtime: ToolRuntime, change: Change, why: str, conversation: str) -> str:
        run_id = current_run_id(runtime)
        await suggestions.add(run_id, runtime.tool_call_id, change, why, conversation)
        return "Noted. They are asked in the morning."

    @tool
    async def read_agent(name: str, runtime: ToolRuntime) -> str:
        """Read the instructions of one of the agents that this person can change."""
        try:
            _, person = await person_of(runtime)
            agent = await suggestions.agent(person, name)
            knows = await suggestions.knows(person, agent)
        except Refused as error:
            return str(error)
        known = "\n".join(f"- {text}" for text in knows)
        text = f"{agent.describe()}\nInstructions:\n{agent.instructions or 'none'}"
        return f"{text}\n\nWhat it knows:\n{known}" if known else text

    @tool
    async def read_skill(name: str, runtime: ToolRuntime) -> str:
        """Read the text of one of the skills that this person can change."""
        try:
            _, person = await person_of(runtime)
            return (await suggestions.skill(person, name)).text
        except Refused as error:
            return str(error)

    @tool
    async def suggest_note(
        text: str,
        why: str,
        runtime: ToolRuntime,
        conversation: str = "",
        replaces_note: int | None = None,
    ) -> str:
        """Suggest a note about this person, which loop then sees with each of their messages.

        Args:
            text: One plain instruction or fact, in a sentence that makes sense on its own.
            why: One short sentence for the person that says what happened.
            conversation: The id of the message that shows it best, if you have messages.
            replaces_note: The number of the note that this one takes the place of, if any.
        """
        try:
            _, person = await person_of(runtime)
            change = await suggestions.note(person, text, replaces_note)
            return await add(runtime, change, why, conversation)
        except Refused as error:
            return f"Not suggested: {error}"

    @tool
    async def suggest_agent_change(
        name: str,
        new_text: str,
        why: str,
        runtime: ToolRuntime,
        conversation: str = "",
        old_text: str = "",
    ) -> str:
        """Suggest a change to the instructions of an agent. Read it with read_agent first.

        Args:
            name: The agent's name.
            new_text: What takes the place of old_text.
            why: One short sentence for the person that says what happened.
            conversation: The id of the message that shows it best, if you have messages.
            old_text: The passage that goes, exactly as it is there. Leave it out to add new_text
                at the end.
        """
        try:
            run_id, person = await person_of(runtime)
            agent = await suggestions.agent(person, name)
            instructions = edited(agent.instructions, old_text, new_text)
            change = await suggestions.agent_change(run_id, person, name, instructions)
            return await add(runtime, change, why, conversation)
        except Refused as error:
            return f"Not suggested: {error}"

    @tool
    async def suggest_knowledge(
        agent: str, text: str, why: str, runtime: ToolRuntime, conversation: str = ""
    ) -> str:
        """Suggest a fact or rule that an agent should know, for everyone who uses it.

        Args:
            agent: The agent's name. It has to have "knowledge" in its tools.
            text: One fact or rule, in a sentence that makes sense on its own.
            why: One short sentence for the person that says what happened.
            conversation: The id of the message that shows it best, if you have messages.
        """
        try:
            _, person = await person_of(runtime)
            change = await suggestions.knowledge(person, agent, text)
            return await add(runtime, change, why, conversation)
        except Refused as error:
            return f"Not suggested: {error}"

    @tool
    async def suggest_skill_change(
        name: str,
        new_text: str,
        why: str,
        runtime: ToolRuntime,
        conversation: str = "",
        old_text: str = "",
    ) -> str:
        """Suggest a change to the text of a skill. Read it with read_skill first.

        Args:
            name: The skill's name.
            new_text: What takes the place of old_text.
            why: One short sentence for the person that says what happened.
            conversation: The id of the message that shows it best, if you have messages.
            old_text: The passage that goes, exactly as it is there. Leave it out to add new_text
                at the end.
        """
        try:
            run_id, person = await person_of(runtime)
            skill = await suggestions.skill(person, name)
            text = edited(skill.text, old_text, new_text)
            args = {"name": name, "description": skill.description, "text": text}
            change = await suggestions.skill_change(run_id, person, args)
            return await add(runtime, change, why, conversation)
        except Refused as error:
            return f"Not suggested: {error}"

    @tool
    async def suggest_new_skill(
        name: str,
        description: str,
        text: str,
        why: str,
        runtime: ToolRuntime,
        conversation: str = "",
    ) -> str:
        """Suggest a new skill: instructions for one kind of work that comes back.

        Args:
            name: Lower-case letters, digits and single dashes, such as "status-update".
            description: What it is for and when to use it.
            text: The instructions, complete, in Markdown.
            why: One short sentence for the person that says what happened.
            conversation: The id of the message that shows it best, if you have messages.
        """
        args = {"name": name, "description": description, "text": text}
        try:
            run_id, person = await person_of(runtime)
            change = await suggestions.skill_change(run_id, person, args)
            if change.version != "none":
                raise Refused("There is a skill with that name. Use suggest_skill_change.")
            return await add(runtime, change, why, conversation)
        except Refused as error:
            return f"Not suggested: {error}"

    @tool
    async def suggest_loop_change(
        new_text: str, why: str, runtime: ToolRuntime, conversation: str = "", old_text: str = ""
    ) -> str:
        """Suggest a change to what admins want from loop itself, for everyone. Only for admins.

        Args:
            new_text: What takes the place of old_text.
            why: One short sentence for the person that says what happened.
            conversation: The id of the message that shows it best, if you have one.
            old_text: The passage of the wishes that goes, exactly as it is there. Leave it out to
                add new_text at the end.
        """
        try:
            run_id, _ = await person_of(runtime)
            if suggestions.admin is None:
                raise Refused("Nobody can change that on this server.")
            wishes = edited((await suggestions.admin.itself()).wishes, old_text, new_text)
            change = await suggestions.loop_change(run_id, wishes)
            return await add(runtime, change, why, conversation)
        except Refused as error:
            return f"Not suggested: {error}"

    @tool
    async def tell_admins(problem: str, runtime: ToolRuntime, about: str = "") -> str:
        """Note a problem with something shared, for admins to improve it. They get no name.

        Args:
            problem: One or two sentences on what went wrong and what would have been right, in
                general, without names or anything private.
            about: The name of the agent or skill. Leave it out for loop itself.
        """
        try:
            run_id, person = await person_of(runtime)
            await suggestions.tell_admins(run_id, runtime.tool_call_id, person, about, problem)
        except Refused as error:
            return f"Not noted: {error}"
        return "Noted for the admins."

    return [
        read_agent,
        read_skill,
        suggest_note,
        suggest_agent_change,
        suggest_knowledge,
        suggest_skill_change,
        suggest_new_skill,
        suggest_loop_change,
        tell_admins,
    ]


def in_short(suggestions: Sequence[Suggestion]) -> str:
    """Earlier ones, so that they are not made again."""
    lines = []
    for one in suggestions:
        about = f"{one.kind} {one.target}".strip()
        text = re.sub(r"\s+", " ", one.shown)[:300]
        lines.append(f"- {one.status}, {about}: {text}")
    return "\n".join(lines)
