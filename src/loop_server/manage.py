"""Changes to an agent besides what it does: pausing it, its name, its owner and its versions.

Like all changes, each waits for the person's yes, and their role is checked in code: before they
are asked, and again when the change is made.
"""

import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime
from psycopg import AsyncConnection
from psycopg.errors import UniqueViolation

from loop_server.custom import (
    MAX_PER_PERSON,
    NAME,
    RESERVED,
    By,
    CustomAgent,
    CustomAgents,
    Refused,
    warning,
)
from loop_server.db import RunQueue
from loop_server.guard import Access, NotPossible, current_run_id
from loop_server.people import as_person
from loop_server.schedules import next_time
from loop_server.wording import changed_lines, label, value

ACCESS = {"change_agent": Access.ASK}
# What counts for a value of an agent that is not given. For the others, it is an empty list.
OTHERWISE = {
    **{"timezone": "UTC", "cron": None, "runs_as": None},
    **{"watch_inbox": False, "without_notes": False},
}
CHANGES = ("pause", "new_name", "new_owner", "version")


class Manage:
    def __init__(self, agents: CustomAgents) -> None:
        self.agents = agents
        self.pool = agents.pool

    async def refusal(self, by: By, args: dict[str, Any]) -> str | None:
        try:
            await self._check(by, args)
        except Refused as error:
            return str(error)
        return None

    async def _check(self, by: By, args: dict[str, Any]) -> tuple[str, CustomAgent, str]:
        """Who asks, for which agent, and which of the changes it is."""
        agents = self.agents
        person = await agents.person_of(by)
        if not person:
            raise Refused("This only works in Slack, where it is clear who is asking.")
        agent = await agents.named(str(args.get("name", "")))
        if agent is None or not agent.is_shown_to(person):
            raise Refused("There is no agent with that name.")
        # Whoever has an inbox connected needs no role for its agent.
        if not agent.watches_inbox:
            await agents.check_role(person, await agents.roles.of(person), agent)
        chosen = [name for name in CHANGES if args.get(name) is not None]
        if len(chosen) != 1:
            raise Refused(f"Give exactly one of {', '.join(CHANGES)}.")
        [change] = chosen
        new = args[change]
        if change == "pause" and bool(new) == agent.paused:
            raise Refused(f"{agent.name} is {'already' if new else 'not'} paused.")
        if change == "new_name":
            if not re.fullmatch(NAME, str(new)):
                raise Refused("A name has 2 to 30 lower-case letters, digits and dashes.")
            if new in RESERVED or await agents.named(new):
                raise Refused("That name is taken. Choose another one.")
        if change == "new_owner":
            await self._check_owner(agent, new)
        if change == "version":
            await self._restored(by, person, agent, new)
        return person, agent, change

    async def _check_owner(self, agent: CustomAgent, new: Any) -> None:
        if agent.watches_inbox:
            raise Refused(f"New email to {agent.owner} starts {agent.name}, so it stays theirs.")
        owner = as_person(str(new))
        if not owner:
            raise Refused("Give the new owner's email address.")
        if owner == agent.owner:
            raise Refused(f"{agent.name} is theirs already.")
        if await self.agents.roles.of(owner) == "member":
            raise Refused(f"{owner} needs the builder or admin role first, to change it.")
        if await self.agents.count(owner) >= MAX_PER_PERSON:
            raise Refused(f"One person can have {MAX_PER_PERSON} agents.")

    async def _restored(
        self, by: By, person: str, agent: CustomAgent, number: Any
    ) -> dict[str, Any]:
        """What to save, for the agent to be as it was in this version."""
        versions = await self.agents.versions(agent)
        if not isinstance(number, int) or not 1 <= number < len(versions):
            raise Refused(f"Give the number of an earlier version, from 1 to {len(versions) - 1}.")
        old, _ = versions[number - 1]
        args = to_save(old, person)
        if reason := await self.agents.refusal(by, "save_agent", args):
            raise Refused(f"That version cannot come back: {reason}")
        return args

    async def preview(self, by: By, args: dict[str, Any]) -> dict[str, Any]:
        try:
            person, agent, change = await self._check(by, args)
            new = args[change]
            if change == "pause":
                text = _about_pausing(agent, new)
            elif change == "new_name":
                text = f"{agent.name} gets the name {new}. Nothing else about it changes."
            elif change == "new_owner":
                text = (
                    f"{agent.name} goes from {agent.owner} to {as_person(new)}, who can then "
                    "change and remove it."
                )
                if agent.starts_by():
                    text += f" By itself, it still runs as {agent.runner}."
            else:
                restored = await self._restored(by, person, agent, new)
                text = f"Back to version {new}.\n"
                text += what_changes(agent, "save_agent", restored, person)
                text += warning(restored, person)
        except Refused as error:
            raise NotPossible(str(error)) from None
        return {"text": text, "version": str(agent.version)}

    async def make(self, run_id: UUID, call_id: str, args: dict[str, Any]) -> str:
        await self._check(run_id, args)
        shown = await RunQueue(self.pool).preview_of(run_id, call_id)
        return await self.change(run_id, args, shown["version"])

    async def change(self, by: By, args: dict[str, Any], seen: str) -> str:
        """seen: the version of the agent that the person saw when they said yes."""
        person, agent, change = await self._check(by, args)
        if seen != str(agent.version):
            raise Refused("The agent was changed since they were asked. Ask them again.")
        new = args[change]
        if change == "version":
            restored = await self._restored(by, person, agent, new)
            saved = await self.agents.save(by, restored, keeps_channel=True)
            waits = f"\n{saved.waits_for} is asked to agree first." if saved.waits_for else ""
            return f"It is as in version {new} again.{waits}\n{saved.describe()}"
        async with self.pool.connection() as conn, conn.transaction():
            if change == "pause":
                await self._pause(conn, agent, new)
            elif change == "new_owner":
                await conn.execute(
                    "update custom_agents set owner = %s where id = %s", (as_person(new), agent.id)
                )
            else:
                try:
                    async with conn.transaction():
                        await conn.execute(
                            "update custom_agents set name = %s where id = %s", (new, agent.id)
                        )
                except UniqueViolation:
                    raise Refused("Someone else just used that name.") from None
        return "Done."

    async def _pause(self, conn: AsyncConnection, agent: CustomAgent, pause: bool) -> None:
        if pause:
            await conn.execute(
                "update custom_agents set paused_at = now() where id = %s", (agent.id,)
            )
            return
        # Without a next time it has no schedule, or someone's leaving ended that.
        next_at = agent.next_at and next_time(agent.cron, agent.timezone, datetime.now(UTC))
        await conn.execute(
            "update custom_agents set paused_at = null, next_at = %s where id = %s",
            (next_at, agent.id),
        )
        # It starts with the pull requests that are new from now on.
        await conn.execute("delete from repositories where agent_id = %s", (agent.id,))


def to_save(agent: CustomAgent, person: str) -> dict[str, Any]:
    """What this person has to save for the agent to be as in this version."""
    args: dict[str, Any] = {
        "name": agent.name,
        "instructions": agent.instructions,
        "tools": agent.tools,
        "skills": agent.skills,
        "cron": agent.cron,
        "timezone": agent.timezone,
        "watch_repositories": agent.watches,
        "watch_inbox": agent.watches_inbox,
        "without_notes": agent.without_notes,
    }
    # Whoever it ran as has to agree again, unless they are the one who saves it.
    if (agent.cron or agent.watches) and agent.runner != person:
        args["runs_as"] = agent.runner
    return args


def _about_pausing(agent: CustomAgent, pause: bool) -> str:
    by_itself = agent.starts_by()
    if pause:
        text = f"{agent.name} stops until someone resumes it. Nobody can use it meanwhile."
        if by_itself:
            text += f" What comes in meanwhile is not made up for: {by_itself}."
        return f"{text} What it is working on now, it finishes."
    text = f"{agent.name} works again from now on."
    return f"{text} It is started by {by_itself}." if by_itself else text


def what_changes(existing: CustomAgent, tool: str, args: dict[str, Any], saver: str) -> str:
    """How the agent that is there now differs from what would take its place."""
    if tool == "remove_agent":
        if existing.watches_inbox:
            return f"{existing.describe()}.\nNew email then starts nothing any more."
        return f"{existing.name}, made by {existing.owner}. It will be gone for everyone."
    by_itself = bool(existing.cron or existing.watches)
    now = {
        "tools": sorted(existing.tools),
        "skills": sorted(existing.skills),
        "cron": existing.cron,
        "timezone": existing.timezone,
        "watch_repositories": existing.watches,
        "watch_inbox": existing.watches_inbox,
        "runs_as": existing.runner if by_itself else None,
        "without_notes": existing.without_notes,
    }
    if args.get("cron") or args.get("watch_repositories"):
        args = {**args, "runs_as": as_person(args.get("runs_as") or saver)}
    changes = []
    for name, old in now.items():
        new = args.get(name) or OTHERWISE.get(name, [])
        new = sorted(new) if name in ("tools", "skills") else new
        if new != old:
            changes.append(f"{label(name)}: {value(old)} → {value(new)}")
    if diff := changed_lines(existing.instructions, str(args.get("instructions", ""))):
        changes += ["Instructions (- goes, + is new):", *diff]
    title = existing.describe().splitlines()[0]
    return "\n".join([title, *(changes or ["Nothing changes"])])


def manage_tools(manage: Manage) -> list[BaseTool]:
    @tool
    async def change_agent(
        name: str,
        runtime: ToolRuntime,
        pause: bool | None = None,
        new_name: str | None = None,
        new_owner: str | None = None,
        version: int | None = None,
    ) -> str:
        """Pause, resume, rename or hand over an agent, or take it back to an earlier version.

        One change for each call. The person sees it and approves it first. For what the agent does,
        use save_agent.

        Args:
            name: The agent's name now.
            pause: True to stop it for a while, False to resume it.
            new_name: Another name. Letters, digits and dashes.
            new_owner: The email address of the person it belongs to from then on.
            version: The number of the earlier version, from show_agent.
        """
        values = (pause, new_name, new_owner, version)
        args = {"name": name, **dict(zip(CHANGES, values, strict=True))}
        try:
            return await manage.make(current_run_id(runtime), runtime.tool_call_id, args)
        except Refused as error:
            return f"Not changed: {error}"

    return [change_agent]
