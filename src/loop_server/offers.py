"""Lets an admin suggest a change to the agent for someone else's email.

That agent works with the person's inbox and access, so the change counts only once they agree. What
they had set for it is theirs alone to see: the admin only adds to it, and is not shown the rest.
"""

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime
from psycopg.rows import class_row

from loop_server.custom import By, CustomAgent, CustomAgents, Refused, warning
from loop_server.db import RunQueue, clean
from loop_server.guard import Access, NotPossible, current_run_id
from loop_server.manage import what_changes
from loop_server.people import as_person
from loop_server.wording import lines

ACCESS = {"offer_email_change": Access.ASK, "answer_email_offer": Access.ASK}
MAX_INSTRUCTIONS = 4_000


@dataclass(frozen=True)
class Offer:
    id: UUID
    offered_by: str
    instructions: str
    tools: list[str]
    skills: list[str]


class Offers:
    def __init__(self, agents: CustomAgents) -> None:
        self.agents = agents
        self.pool = agents.pool

    async def refusal(self, by: By, tool_name: str, args: dict[str, Any]) -> str | None:
        try:
            await self._check(by, tool_name, args)
        except Refused as error:
            return str(error)
        return None

    async def _check(self, by: By, tool_name: str, args: dict[str, Any]) -> Any:
        person = await self.agents.person_of(by)
        if tool_name == "answer_email_offer":
            return await self._waiting(person)
        if await self.agents.roles.of(person) != "admin":
            raise Refused(await self.agents.who_can("Only an admin can suggest this."))
        owner = as_person(str(args.get("person", "")))
        if not owner:
            raise Refused("Give the person's email address.")
        if owner == person:
            raise Refused("This is their own agent. Change it with save_agent.")
        if not (args.get("instructions") or args.get("tools") or args.get("skills")):
            raise Refused("Say what to add: instructions, tools or skills.")
        if len(args.get("instructions") or "") > MAX_INSTRUCTIONS:
            raise Refused(f"The instructions can have {MAX_INSTRUCTIONS} characters.")
        agent = await self.agents.of_inbox(owner)
        if agent is None:
            raise Refused(f"{owner} has no agent for email. They can ask for one.")
        await self.agents.check_tools(args.get("tools") or [])
        await self.agents.check_skills(args.get("skills") or [])
        return person, agent

    async def _waiting(self, person: str | None) -> tuple[CustomAgent, Offer, dict[str, Any]]:
        """The person's agent, what was suggested for it, and all that would be saved."""
        agent = await self.agents.of_inbox(person) if person else None
        offer = None
        if agent:
            async with self.pool.connection() as conn:
                cur = conn.cursor(row_factory=class_row(Offer))
                await cur.execute(
                    "select id, offered_by, instructions, tools, skills from agent_offers "
                    "where agent_id = %s and ended_at is null",
                    (agent.id,),
                )
                offer = await cur.fetchone()
        if offer is None:
            raise Refused("No change to the agent for their email waits for them.")
        args = {
            "name": agent.name,
            "instructions": "\n".join(filter(None, (agent.instructions, offer.instructions))),
            "tools": sorted({*agent.tools, *offer.tools}),
            "skills": sorted({*agent.skills, *offer.skills}),
            "watch_inbox": True,
            "without_notes": agent.without_notes,
        }
        return agent, offer, args

    async def preview(self, by: By, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            found = await self._check(by, tool_name, args)
        except Refused as error:
            raise NotPossible(str(error)) from None
        if tool_name == "offer_email_change":
            _, agent = found
            added = {name: args.get(name) for name in ("instructions", "tools", "skills")}
            text = (
                f"For the agent that drafts {agent.owner}'s email. This is added to what it has, "
                f"and counts only once {agent.owner} agrees. I ask them with a direct message.\n\n"
                f"{lines(added)}{warning({**added, 'watch_inbox': True}, agent.owner)}"
            )
            return {"text": text}
        agent, offer, new = found
        if args.get("agree", True):
            text = f"{offer.offered_by} suggests this for the agent that drafts your email.\n\n"
            text += what_changes(agent, "save_agent", new, agent.owner)
            text += warning(new, agent.owner)
        else:
            text = f"The agent for your email stays as it is, without what {offer.offered_by} "
            text += "suggested."
        return {"text": text, "offer": str(offer.id), "version": str(agent.version)}

    async def make(self, by: By, args: dict[str, Any]) -> CustomAgent:
        """Save what an admin suggests. It takes the place of an earlier one that still waits."""
        person, agent = await self._check(by, "offer_email_change", args)
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("select 1 from custom_agents where id = %s for update", (agent.id,))
            await conn.execute(
                "update agent_offers set ended_at = now() where agent_id = %s and ended_at is null",
                (agent.id,),
            )
            await conn.execute(
                "insert into agent_offers (id, agent_id, offered_by, instructions, tools, skills) "
                "values (%s, %s, %s, %s, %s, %s)",
                (
                    uuid4(),
                    agent.id,
                    person,
                    clean(args.get("instructions") or "").strip(),
                    sorted(set(args.get("tools") or [])),
                    sorted(set(args.get("skills") or [])),
                ),
            )
        return agent

    async def answer(self, run_id: UUID, call_id: str, agree: bool) -> None:
        shown = await RunQueue(self.pool).preview_of(run_id, call_id)
        await self.decide(run_id, agree, shown)

    async def decide(self, by: By, agree: bool, shown: dict[str, Any]) -> None:
        """shown: what preview() told when they answered."""
        agent, offer, new = await self._check(by, "answer_email_offer", {})
        if (shown["offer"], shown["version"]) != (str(offer.id), str(agent.version)):
            raise Refused("It was changed since they were asked. Ask them again.")
        if agree:
            if await self.agents.roles.of(offer.offered_by) != "admin":
                raise Refused(f"{offer.offered_by} is no longer an admin, so this does not count.")
            await self.agents.save(by, new, granted=offer.tools)
        async with self.pool.connection() as conn:
            await conn.execute(
                "update agent_offers set ended_at = now(), agreed = %s where id = %s",
                (agree, offer.id),
            )


def offer_tools(offers: Offers) -> list[BaseTool]:
    @tool
    async def offer_email_change(
        person: str,
        runtime: ToolRuntime,
        instructions: str = "",
        tools: list[str] | None = None,
        skills: list[str] | None = None,
    ) -> str:
        """Suggest a change to the agent that drafts someone else's email. Only admins can.

        It is added to what that agent has, which is private to the person, and counts once they
        agree. The admin approves the suggestion first.

        Args:
            person: The email address of the person whose inbox it is.
            instructions: What to add to its instructions.
            tools: Tools to add, named as in save_agent.
            skills: Skills to add, from list_skills.
        """
        args = {"person": person, "instructions": instructions, "tools": tools, "skills": skills}
        try:
            agent = await offers.make(current_run_id(runtime), args)
        except Refused as error:
            return f"Not suggested: {error}"
        return f"{agent.owner} now gets a direct message about it. It counts once they agree."

    @tool
    async def answer_email_offer(runtime: ToolRuntime, agree: bool = True) -> str:
        """Show this person the change that an admin suggested to the agent for their email.

        Call it at once when they want to see or accept it. They see exactly what changes, and it
        counts if they approve.

        Args:
            agree: False only if they already said that they do not want it.
        """
        try:
            await offers.answer(current_run_id(runtime), runtime.tool_call_id, agree)
        except Refused as error:
            return f"Not changed: {error}"
        return "Saved. It counts from the next email on." if agree else "It stays as it is."

    return [offer_email_change, answer_email_offer]
