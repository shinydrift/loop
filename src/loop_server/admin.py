"""What admins change for everyone by asking loop: skills, and what loop itself should do.

They see exactly what will be saved, and which agents it reaches, and approve that. Agents get what
is new with the next message.
"""

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime
from psycopg_pool import AsyncConnectionPool

from loop_server import offers
from loop_server.connection_admin import CHANGES as CONNECTION_CHANGES
from loop_server.connection_admin import ConnectionAdmin
from loop_server.custom import MAX_SKILLS, By, CustomAgents, Refused
from loop_server.db import RunQueue, clean
from loop_server.guard import Access, NotPossible, current_run_id
from loop_server.manage import Manage
from loop_server.offers import Offers
from loop_server.skills import MAX_NAME, NAME, BadSkill, Skill, Skills, one_line
from loop_server.tuning import CHANGES as TUNING_CHANGES
from loop_server.tuning import TuningAdmin
from loop_server.wording import changed_lines, label, lines, value

ACCESS = {
    "save_skill": Access.ASK,
    "remove_skill": Access.ASK,
    "change_loop": Access.ASK,
    "show_loop": Access.ALLOW,
}

# So that all of it fits into the question in Slack.
MAX_WRITTEN = 20_000
MAX_SHOWN = 24_000
# These go along with every message.
MAX_WISHES = 4_000

# For the assistant.
ABOUT = """

Admins can have you write, change and remove skills, with save_skill and remove_skill, and change
what you do for everyone, with change_loop. They see exactly what will be saved and approve it, so
do not ask for a yes yourself. A skill is for one kind of work, which agents open when they need it.
What you should always do for everyone is a wish in change_loop."""

WISHES = """

The admins of this team also want this from you, where it does not conflict with your instructions:
{wishes}"""


@dataclass(frozen=True)
class Itself:
    """What admins want from loop itself."""

    wishes: str
    skills: Sequence[str]


class Admin:
    def __init__(self, pool: AsyncConnectionPool, shared: Skills, skills: Sequence[str] = ()):
        """skills: those that loop itself has until an admin changes that."""
        self.pool = pool
        self.shared = shared
        self.skills = skills
        self.agents = CustomAgents(pool, shared)

    async def itself(self) -> Itself:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select wishes, skills from assistant_versions order by seq desc limit 1"
            )
            row = await cur.fetchone()
        return Itself(row["wishes"], row["skills"]) if row else Itself("", list(self.skills))

    async def seen(self, name: str = "") -> str:
        """What save() wants from whoever saw this skill, or loop itself, as it is now."""
        if not name:
            return _version(await self.itself())
        return _version(_load(await self.shared.current(), name))

    async def having(self) -> tuple[Skills, Sequence[str]]:
        """The skills that loop itself can open."""
        return await self.shared.current(), (await self.itself()).skills

    async def as_text(self) -> str:
        """What loop is told about this with each message, or nothing."""
        itself = await self.itself()
        wishes = WISHES.format(wishes=itself.wishes) if itself.wishes else ""
        return wishes + (await self.shared.current()).as_text(itself.skills)

    async def refusal(self, by: By, tool_name: str, args: dict[str, Any]) -> str | None:
        try:
            await self._check(by, tool_name, args)
        except Refused as error:
            return str(error)
        return None

    async def _check(self, by: By, tool_name: str, args: dict[str, Any]) -> str:
        """Who asks, if they may."""
        person = await self.agents.person_of(by)
        if await self.agents.roles.of(person) != "admin":
            raise Refused(await self.agents.who_can("Only an admin can change this."))
        if tool_name == "change_loop":
            await self._new_itself(args)
        elif tool_name == "save_skill":
            _new_skill(args)
        else:
            name = str(args.get("name", ""))
            if not (now := await self.shared.current()).by_admin(name):
                raise Refused(
                    f"{name} is in the server's folder of skills, so it cannot be removed here. "
                    "Agents can go without it."
                    if name in now.names()
                    else f"There is no skill {name}."
                )
        return person

    async def _new_itself(self, args: dict[str, Any]) -> Itself:
        now = await self.itself()
        wishes, skills = args.get("wishes"), args.get("skills")
        if wishes is None and skills is None:
            raise Refused("Give wishes, skills or both.")
        wishes = now.wishes if wishes is None else clean(wishes).strip()
        if len(wishes) > MAX_WISHES:
            raise Refused(
                f"Wishes go along with every message, so they can have {MAX_WISHES} characters. "
                "Make a skill of what is only needed at times."
            )
        if skills is not None:
            if len(skills) > MAX_SKILLS:
                raise Refused(f"It can have {MAX_SKILLS} skills.")
            await self.agents.check_skills(skills)
        return Itself(wishes, now.skills if skills is None else sorted(set(skills)))

    async def preview(self, by: By, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            await self._check(by, tool_name, args)
            if tool_name == "change_loop":
                now, new = await self.itself(), await self._new_itself(args)
                return {"text": _about_itself(now, new), "version": _version(now)}
        except Refused as error:
            raise NotPossible(str(error)) from None
        name = args["name"]
        skills = await self.shared.current()
        old = _load(skills, name)
        if tool_name == "save_skill":
            text = _about_skill(name, old, *_new_skill(args))
        elif name in skills.in_folder():
            text = f"The skill {name} goes back to how it is in the server's folder."
        else:
            text = f"The skill {name} is gone. Agents that have it do without."
        return {"text": f"{text}\n\n{await self.who_has(name)}", "version": _version(old)}

    async def who_has(self, name: str) -> str:
        found = [agent for agent in await self.agents.all() if name in agent.skills]
        # What someone has their own email agent do is not for others to see.
        shown = [agent.name for agent in found if agent.is_shown_to(None)]
        if name in (await self.itself()).skills:
            shown.append("loop itself")
        if private := len([agent for agent in found if not agent.is_shown_to(None)]):
            shown.append(f"{private} for email")
        return f"Agents that have it: {', '.join(shown) or 'none yet'}"

    async def make(self, run_id: UUID, call_id: str, tool_name: str, args: dict[str, Any]) -> None:
        """Make a change that was approved. The guard calls this once at most."""
        shown = await RunQueue(self.pool).preview_of(run_id, call_id)
        await self.save(run_id, tool_name, args, shown["version"])

    async def save(self, by: By, tool_name: str, args: dict[str, Any], version: str) -> None:
        """version: what was there when the person saw the change."""
        person = await self._check(by, tool_name, args)
        is_itself = tool_name == "change_loop"
        old = await self.itself() if is_itself else _load(await self.shared.current(), args["name"])
        if version != _version(old):
            raise Refused("It was changed since they were asked. Look at it again.")
        async with self.pool.connection() as conn:
            if is_itself:
                new = await self._new_itself(args)
                await conn.execute(
                    "insert into assistant_versions (wishes, skills, saved_by) values (%s, %s, %s)",
                    (new.wishes, list(new.skills), person),
                )
                return
            is_removed = tool_name == "remove_skill"
            description, text = ("", "") if is_removed else _new_skill(args)
            await conn.execute(
                "insert into skill_versions (name, description, text, is_removed, saved_by) "
                "values (%s, %s, %s, %s, %s)",
                (args["name"], description, text, is_removed, person),
            )


def _new_skill(args: dict[str, Any]) -> tuple[str, str]:
    """The description and the text, as they will be saved."""
    if not re.fullmatch(NAME, str(args.get("name", ""))) or len(args["name"]) > MAX_NAME:
        raise Refused(
            f"The name has to be lower-case letters, digits and single dashes, up to {MAX_NAME} "
            "characters."
        )
    try:
        description = one_line(clean(str(args.get("description", ""))))
    except BadSkill as error:
        raise Refused(str(error)) from None
    text = clean(str(args.get("text", ""))).strip()
    if not 1 <= len(text) <= MAX_WRITTEN:
        raise Refused(f"The text has to have 1 to {MAX_WRITTEN} characters.")
    return description, text


def _load(skills: Skills, name: str) -> Skill | None:
    try:
        return skills.load(name)
    except BadSkill:
        return None


def _version(of: Skill | Itself | None) -> str:
    """Changes with whatever the person was shown, also when that is a file on the server."""
    if of is None:
        return "none"
    parts = (of.wishes, *of.skills) if isinstance(of, Itself) else (of.description, of.text)
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def _about_skill(name: str, old: Skill | None, description: str, text: str) -> str:
    whole = lines({"description": description, "text": text})
    if old is None:
        return f"New skill {name}\n{whole}"
    changes = []
    if old.description != description:
        changes.append(f"Description: {value(old.description)} → {value(description)}")
    if diff := changed_lines(old.text, text):
        changes += ["Text (- goes, + is new):", *diff]
    shown = "\n".join(changes or ["Nothing changes"])
    # Both would not fit into the question.
    if len(shown) > MAX_SHOWN:
        shown = f"All of it is new:\n{whole}"
    if old.files:
        shown += f"\nIts other files stay: {', '.join(old.files)}"
    return f"Skill {name}\n{shown}"


def _about_itself(old: Itself, new: Itself) -> str:
    changes = []
    if diff := changed_lines(old.wishes, new.wishes):
        changes += ["Wishes (- goes, + is new):", *diff]
    if sorted(old.skills) != sorted(new.skills):
        before, after = value(sorted(old.skills)), value(sorted(new.skills))
        changes.append(f"{label('skills')}: {before} → {after}")
    return "\n".join(["loop itself, for everyone", *(changes or ["Nothing changes"])])


class Rules:
    """What the assistant's guard asks before it puts a change to a person."""

    def __init__(
        self,
        agents: CustomAgents,
        admin: Admin | None = None,
        connecting: ConnectionAdmin | None = None,
        tuning: TuningAdmin | None = None,
    ) -> None:
        self.agents = agents
        self.tuning = tuning
        self.connecting = connecting
        self.manage = Manage(agents)
        self.offers = Offers(agents)
        self.admin = admin

    async def refusal(self, by: By, tool_name: str, args: dict[str, Any]) -> str | None:
        if tool_name == "change_agent":
            return await self.manage.refusal(by, args)
        if tool_name in offers.ACCESS:
            return await self.offers.refusal(by, tool_name, args)
        if tool_name in CONNECTION_CHANGES:
            return await self.connecting.refusal(by, tool_name, args)
        if tool_name in TUNING_CHANGES:
            return await self.tuning.refusal(by, tool_name, args)
        if tool_name in ACCESS:
            return await self.admin.refusal(by, tool_name, args)
        return await self.agents.refusal(by, tool_name, args)

    async def preview(self, by: By, tool_name: str, args: dict[str, Any]) -> dict[str, Any] | None:
        if tool_name == "change_agent":
            return await self.manage.preview(by, args)
        if tool_name in offers.ACCESS:
            return await self.offers.preview(by, tool_name, args)
        if tool_name in CONNECTION_CHANGES:
            return await self.connecting.preview(by, tool_name, args)
        if tool_name in TUNING_CHANGES:
            return await self.tuning.preview(by, tool_name, args)
        if tool_name in ACCESS:
            return await self.admin.preview(by, tool_name, args)
        return await self.agents.preview(by, tool_name, args)


def admin_tools(admin: Admin) -> list[BaseTool]:
    async def make(runtime: ToolRuntime, tool_name: str, args: dict[str, Any], done: str) -> str:
        try:
            await admin.make(current_run_id(runtime), runtime.tool_call_id, tool_name, args)
        except Refused as error:
            return f"Not changed: {error}"
        return done

    @tool
    async def save_skill(name: str, description: str, text: str, runtime: ToolRuntime) -> str:
        """Write a skill, or replace all of an existing one. Only admins can, and they approve it.

        To change one, look at it with list_skills first, and keep what they do not want changed.

        Args:
            name: Lower-case letters, digits and single dashes, such as "status-update".
            description: What it is for and when to use it, as agents see only this until they open
                the skill.
            text: The instructions, complete, in Markdown.
        """
        args = {"name": name, "description": description, "text": text}
        done = "Saved. It counts from the next message on, for every agent that has it."
        return await make(runtime, "save_skill", args, done)

    @tool
    async def remove_skill(name: str, runtime: ToolRuntime) -> str:
        """Remove a skill that an admin wrote. Only admins can, and they approve it.

        If the server's folder has one of the same name, that one counts again.
        """
        return await make(runtime, "remove_skill", {"name": name}, "Removed.")

    @tool
    async def show_loop() -> str:
        """Show what admins want from you, besides your instructions, and your own skills."""
        itself = await admin.itself()
        skills = ", ".join(itself.skills) or "none"
        return f"Skills: {skills}\nWishes:\n{itself.wishes or 'none'}"

    @tool
    async def change_loop(
        runtime: ToolRuntime, wishes: str | None = None, skills: list[str] | None = None
    ) -> str:
        """Change what you yourself do for everyone. Only admins can, and they approve it.

        For what one person wants for themselves, use remember.

        Args:
            wishes: All that admins want from you, as it goes along with every message. This
                replaces the wishes that show_loop has. Empty for none. Leave it out to keep them.
            skills: All your own skills, by name. An empty list for none. Leave it out to keep them.
        """
        args = {"wishes": wishes, "skills": skills}
        return await make(
            runtime, "change_loop", args, "Saved. It counts from the next message on."
        )

    return [save_skill, remove_skill, show_loop, change_loop]
