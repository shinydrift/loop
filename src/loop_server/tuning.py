"""What admins set while the server runs: the spending limits, and a model for each agent.

Whatever they do not set is as in the server's settings. Keys stay there too, so an admin can only
choose among the models that this server has a key for.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime
from psycopg.types.json import Json
from psycopg_pool import AsyncConnectionPool

from loop_server.config import PLAN, Price
from loop_server.custom import PREFIX, By, CustomAgent, CustomAgents, Refused
from loop_server.db import RunQueue
from loop_server.guard import Access, NotPossible, current_run_id
from loop_server.models import Models

ACCESS = {
    "show_settings": Access.ALLOW,
    "change_limits": Access.ASK,
    "choose_model": Access.ASK,
}
CHANGES = {name for name, access in ACCESS.items() if access is Access.ASK}

# What people call each limit, its name in the settings, and what it is for.
LIMITS = {
    "run": ("max_run_usd", "one run"),
    "day": ("max_day_usd", "everything in a day"),
    "person": ("max_person_day_usd", "one person in a day"),
    "strangers": ("max_outside_day_usd", "all emails and new pull requests in a day"),
}
MOST = Decimal(10_000)
ITSELF = "loop"
PROVIDERS = {"anthropic": "Anthropic", "openai": "OpenAI", "google_genai": "Google"}


class Tuning:
    """What is set in the database. Any part of the server can read and change it."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool
        self.queue = RunQueue(pool)

    async def set_limits(self, changes: Mapping[str, Any], person: str) -> None:
        """Keeps the other limits. None goes back to the server's settings."""
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("lock table limit_versions in share row exclusive mode")
            now = await self.queue.limits(conn)
            new = {name: amount for name, amount in {**now, **changes}.items() if amount}
            await conn.execute(
                "insert into limit_versions (limits, set_by) values (%s, %s)",
                (Json({name: str(amount) for name, amount in new.items()}), person),
            )
        # What waits for a limit may go on now.
        await self.queue.try_put_off()

    async def set_model(self, agent_id: UUID | None, model: str | None, person: str) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "insert into model_versions (agent_id, model, set_by) values (%s, %s, %s)",
                (agent_id, model, person),
            )

    async def models(self) -> dict[UUID | None, str]:
        """The model of each agent that has one of its own. None stands for loop itself."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select distinct on (agent_id) agent_id, model from model_versions "
                "order by agent_id, seq desc"
            )
            return {row["agent_id"]: row["model"] for row in await cur.fetchall() if row["model"]}

    async def model_of_run(self, agent: str) -> str | None:
        """What an admin chose for the agent of a run, by its key."""
        if agent != "assistant" and not agent.startswith(PREFIX):
            return None
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select model from model_versions where agent_id is not distinct from "
                "(select agent_id from custom_agent_versions where id = %s) "
                "order by seq desc limit 1",
                (UUID(agent.removeprefix(PREFIX)) if agent.startswith(PREFIX) else None,),
            )
            row = await cur.fetchone()
            return row["model"] if row else None


def amount(value: Any) -> Decimal:
    """Dollars that someone gave for a limit. Raises Refused."""
    try:
        given = Decimal(str(value)).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise Refused("Give each limit as a number of US dollars.") from None
    # Also false for what is not a number.
    if not 0 < given <= MOST:
        raise Refused(f"A limit has to be more than $0 and at most ${MOST:,}.")
    return given


def dollars(limit: Decimal) -> str:
    return f"${limit:.0f}" if limit == int(limit) else f"${limit:.2f}"


@dataclass(frozen=True)
class _Choice:
    agent: CustomAgent | None  # None is loop itself.
    old: str
    new: str
    # None if it goes back to the one in the settings.
    saved: str | None


class TuningAdmin:
    """The same for the assistant's tools, with the checks and with what the admin is shown."""

    def __init__(self, tuning: Tuning, agents: CustomAgents, models: Models) -> None:
        self.tuning = tuning
        self.agents = agents
        self.known = models

    async def refusal(self, by: By, tool_name: str, args: dict[str, Any]) -> str | None:
        try:
            await self._check(by, tool_name, args)
        except Refused as error:
            return str(error)
        return None

    async def limits(self) -> dict[str, Decimal]:
        settings = self.known.settings
        now = {name: getattr(settings, name) for name, _ in LIMITS.values()}
        return now | await self.tuning.queue.limits()

    async def seen_limits(self) -> str:
        """What change() wants from whoever saw the limits as they are now."""
        return _version(await self.limits())

    async def _check(self, by: By, tool_name: str, args: dict[str, Any]) -> tuple[str, Any]:
        person = await self.agents.person_of(by)
        if await self.agents.roles.of(person) != "admin":
            raise Refused(await self.agents.who_can("Only an admin can change this."))
        if tool_name == "change_limits":
            given = {LIMITS[name][0]: amount(args[name]) for name in LIMITS if args.get(name)}
            given |= {name: None for name, _ in LIMITS.values() if args.get("reset")}
            if not given:
                raise Refused("Say which limit to change, or reset them all.")
            return person, given
        return person, await self._choice(person, args)

    async def _choice(self, person: str, args: dict[str, Any]) -> _Choice:
        name, model = str(args.get("agent", "")).lower(), args.get("model")
        agent = None
        if name != ITSELF:
            agent = await self.agents.named(name)
            if agent is None or not agent.is_shown_to(person):
                raise Refused("There is no agent with that name.")
        if model and (problem := self.known.problem(model)):
            there = ", ".join(self.known.usable())
            raise Refused(f"{model} cannot be used: {problem} There are: {there}")
        default = self.known.settings.model
        old = (await self.tuning.models()).get(agent and agent.id) or default
        return _Choice(agent, old, model or default, model or None)

    async def preview(self, by: By, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            _, found = await self._check(by, tool_name, args)
        except Refused as error:
            raise NotPossible(str(error)) from None
        if tool_name == "change_limits":
            now = await self.limits()
            return {"text": self._about_limits(now, found), "version": _version(now)}
        return {"text": self._about_model(found), "version": found.old}

    def _about_limits(self, now: dict[str, Decimal], given: dict[str, Decimal | None]) -> str:
        settings = self.known.settings
        new = {name: given.get(name) or getattr(settings, name) for name in given}
        lines = ["Spending limits in US dollars, for everyone"]
        for name, what in LIMITS.values():
            if name in new:
                lines.append(f"For {what}: {dollars(now[name])} → {dollars(new[name])}")
        after = now | new
        for name, what in LIMITS.values():
            if after[name] > after["max_day_usd"]:
                lines.append(f"The limit for {what} is higher than the one for the whole day.")
        if None in given.values():
            lines.append("All are as in the server's settings again.")
        return "\n".join(lines)

    def _about_model(self, choice: _Choice) -> str:
        who = choice.agent.name if choice.agent else "loop itself, for everyone"
        old, new = choice.old, choice.new
        lines = [f"Model of {who}: {old} → {new}"]
        if new != old:
            lines.append(f"Until now: {self._costs(old)}")
        return "\n".join([*lines, self.about(old, new)])

    def about(self, old: str, new: str) -> str:
        """What it means to go from one model to another."""
        lines = [self._costs(new)]
        provider = new.partition(":")[0]
        if provider == PLAN:
            person = self.known.settings.claude_person
            lines.append(f"It then works for {person} only, as it runs on their own Claude plan.")
        elif provider != old.partition(":")[0]:
            lines.append(f"All that it reads then goes to {PROVIDERS.get(provider, provider)}.")
        return "\n".join(lines)

    def _costs(self, model: str) -> str:
        try:
            price = self.known.settings_for(model).price()
        except ValueError:
            return f"{model} is not set up on this server"
        shown = _price(price)
        if model.startswith(f"{PLAN}:"):
            return f"{model} uses a Claude plan. The limits count it as {shown}"
        return f"{model} costs {shown}"

    async def make(self, run_id: UUID, call_id: str, tool_name: str, args: dict[str, Any]) -> None:
        await self._check(run_id, tool_name, args)
        shown = await RunQueue(self.tuning.pool).preview_of(run_id, call_id)
        await self.change(run_id, tool_name, args, shown["version"])

    async def change(self, by: By, tool_name: str, args: dict[str, Any], seen: str) -> None:
        """seen: what was set when the person said yes, as preview() told it."""
        person, found = await self._check(by, tool_name, args)
        is_limits = tool_name == "change_limits"
        now = _version(await self.limits()) if is_limits else found.old
        if seen != now:
            raise Refused("It was changed since they were asked. Look at it again.")
        if is_limits:
            await self.tuning.set_limits(found, person)
        else:
            agent_id = found.agent.id if found.agent else None
            await self.tuning.set_model(agent_id, found.saved, person)

    async def show(self, run_id: UUID) -> str:
        person = await self.agents.person_of(run_id)
        limits, chosen = await self.limits(), await self.tuning.models()
        lines = ["Spending limits in US dollars, where a day ends at midnight UTC:"]
        lines += [
            f"{word}: {dollars(limits[name])} for {what}" for word, (name, what) in LIMITS.items()
        ]
        default = self.known.settings.model
        lines += ["", f"Model, unless one is chosen for an agent: {default}"]
        shown = [agent for agent in await self.agents.all() if agent.is_shown_to(person)]
        names = {None: "loop itself", **{agent.id: agent.name for agent in shown}}
        for agent_id, model in chosen.items():
            if agent_id in names:
                gone = self.known.problem(model)
                note = f", which cannot be used, so it has {default}: {gone}" if gone else ""
                lines.append(f"{names[agent_id]}: {model}{note}")
        lines += ["", "Models to choose from:"]
        lines += [self._costs(model) for model in self.known.usable()]
        return "\n".join(lines)


def _version(limits: Mapping[str, Decimal]) -> str:
    return json.dumps({name: str(limit.normalize()) for name, limit in sorted(limits.items())})


def _price(price: Price) -> str:
    return f"${price.input} for a million tokens it reads and ${price.output} for those it writes"


def tuning_tools(admin: TuningAdmin) -> list[BaseTool]:
    async def make(runtime: ToolRuntime, tool_name: str, args: dict[str, Any]) -> str:
        try:
            await admin.make(current_run_id(runtime), runtime.tool_call_id, tool_name, args)
        except Refused as error:
            return f"Not changed: {error}"
        return "Changed. It counts from now on."

    @tool
    async def show_settings(runtime: ToolRuntime) -> str:
        """Show the spending limits, which model each agent has, and the models with their costs."""
        return await admin.show(current_run_id(runtime))

    @tool
    async def change_limits(
        runtime: ToolRuntime,
        run: float | None = None,
        day: float | None = None,
        person: float | None = None,
        strangers: float | None = None,
        reset: bool = False,
    ) -> str:
        """Change how much may be spent, in US dollars. Only admins can, and they approve it.

        Give only what changes.

        Args:
            run: For one run.
            day: For everything in a day.
            person: For what one person starts in a day.
            strangers: For all emails and new pull requests together in a day.
            reset: True to go back to the limits in the server's settings.
        """
        args = {"run": run, "day": day, "person": person, "strangers": strangers, "reset": reset}
        return await make(runtime, "change_limits", args)

    @tool
    async def choose_model(agent: str, runtime: ToolRuntime, model: str | None = None) -> str:
        """Choose which model an agent works with. Only admins can, and they approve it.

        Args:
            agent: The agent's name, or "loop" for yourself.
            model: As show_settings names it. Leave it out for the one in the server's settings.
        """
        return await make(runtime, "choose_model", {"agent": agent, "model": model})

    return [show_settings, change_limits, choose_model]
