"""How admins install plugins, keep them up to date and remove them, in Slack and on the web.

Before anything is added, an admin sees all of it: what each agent is told, each skill, each address
that data goes to, and how tools may be used. What a service says about its tools is only known once
an admin is signed in there. So those are switched on in a second step, which shows them in full and
then adds the agents. Each change goes through the same rules as one made by hand.
"""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime

from loop_server.admin import Admin
from loop_server.config import REPOSITORY
from loop_server.connection_admin import ConnectionAdmin
from loop_server.connections import MODES, WHAT_IT_FINDS, Connection, is_usable
from loop_server.custom import MAX_WATCHED, By, CustomAgent, CustomAgents, Person, Refused
from loop_server.db import RunQueue, clean, note_outside_text
from loop_server.guard import Access, NotPossible, current_run_id
from loop_server.plugins import (
    MAX_ANSWER,
    Added,
    Installed,
    Listed,
    Plugin,
    Plugins,
    Template,
    Wanted,
)
from loop_server.signin import GITHUB, MAIL, SignIns
from loop_server.skills import BadSkill
from loop_server.wording import changed_lines, lines, value

ACCESS = {
    "list_plugins": Access.ALLOW,
    "show_plugin": Access.ALLOW,
    "install_plugin": Access.ASK,
    "finish_plugin": Access.ASK,
    "update_plugin": Access.ASK,
    "remove_plugin": Access.ASK,
}
CHANGES = {name for name, access in ACCESS.items() if access is Access.ASK}
# So that all of it fits into the question in Slack.
MAX_SHOWN = 24_000
# What of an agent comes from the plugin. The rest is its owner's.
SHOWN = ("watch_repositories", "instructions", "tools", "skills")
FIELDS = ("instructions", "tools", "skills", "without_notes", "watch_inbox")

# For the assistant.
ABOUT = """

Some of what you can offer comes as plugins, which an admin installs when somebody needs it: for
example GitHub, an inbox at Gmail or Outlook, or web research. When someone asks for something that
neither you nor an agent here can do, look at list_plugins before you say so. If one fits, say what
it adds and offer it. Only admins can install one, with install_plugin. They see all that it adds
and approve it, so do not ask for a yes yourself. First ask them the questions that show_plugin has,
if any. After that, tell them the steps that are left."""


@dataclass(frozen=True)
class Step:
    """What is left to do before all of a plugin works. kind: "account" for a sign-in of whoever
    looks, "finish" for finish_plugin, "inbox" for an inbox of theirs, "channel" for finish_plugin
    in the Slack channel that an agent should write to."""

    kind: str
    text: str
    service: str = ""


class PluginAdmin:
    def __init__(
        self,
        admin: Admin,
        connecting: ConnectionAdmin,
        agents: CustomAgents,
    ) -> None:
        self.admin = admin
        self.connecting = connecting
        self.connections = connecting.connections
        self.agents = agents
        self.plugins = Plugins(agents.pool)

    @property
    def sign_ins(self) -> SignIns | None:
        return self.connections.sign_ins

    # Whether a change can be made

    async def refusal(self, by: By, tool_name: str, args: dict[str, Any]) -> str | None:
        try:
            await self._check(by, tool_name, args)
        except Refused as error:
            return str(error)
        return None

    async def _check(
        self, by: By, tool_name: str, args: dict[str, Any]
    ) -> tuple[str, Plugin, Installed | None]:
        """Who asks, if they may, the plugin as it can be installed now, and as it is."""
        person = await self.agents.person_of(by)
        if await self.agents.roles.of(person) != "admin":
            raise Refused(await self.agents.who_can("Only an admin can change plugins."))
        name = str(args.get("name", ""))
        listed, there = (
            (await self.plugins.listed()).get(name),
            (await self.plugins.installed()).get(name),
        )
        if tool_name == "install_plugin":
            if listed is None:
                raise Refused(f"There is no plugin {name}.")
            if there:
                raise Refused(f"{name} is installed already.")
            await self._check_new(by, listed.plugin)
            self._answers(listed.plugin, args, {})
            return person, listed.plugin, None
        if there is None:
            raise Refused(f"The plugin {name} is not installed.")
        plugin = listed.plugin if listed else there.plugin
        if tool_name == "update_plugin":
            answers = self._answers(plugin, args, there.answers)
            if plugin.hash == there.plugin.hash and answers == there.answers:
                raise Refused(f"There is no other version of {name}.")
            await self._check_new(by, plugin, there)
        return person, plugin, there

    def _answers(
        self, plugin: Plugin, args: Mapping[str, Any], before: Mapping[str, str]
    ) -> dict[str, str]:
        given = {key: clean(str(one)).strip() for key, one in (args.get("answers") or {}).items()}
        asked = {one.key: one.ask for one in plugin.questions}
        needed = {one.key: one.ask for one in plugin.questions if not one.optional}
        if unknown := set(given) - set(asked):
            raise Refused(f"The plugin does not ask for {min(unknown)}.")
        found = {**{key: one for key, one in before.items() if key in asked}, **given}
        found = {key: one for key, one in found.items() if one}
        if missing := [f"{key}: {ask}" for key, ask in needed.items() if key not in found]:
            raise Refused(f"These questions need an answer first. {' '.join(missing)}")
        if any(len(one) > MAX_ANSWER for one in found.values()):
            raise Refused(f"An answer can have {MAX_ANSWER} characters.")
        for one in plugin.agents:
            watched = (plugin.filled(one, found) or {}).get("watch_repositories", [])
            if not all(re.fullmatch(REPOSITORY, name) for name in watched):
                raise Refused("Write repositories as owner/name, with a comma between them.")
            if len(watched) > MAX_WATCHED:
                raise Refused(f"An agent can watch {MAX_WATCHED} repositories.")
        return found

    async def _check_new(self, by: By, plugin: Plugin, there: Installed | None = None) -> None:
        """Whether everything in it that is not there yet can be added."""
        if plugin.mail and (self.sign_ins is None or plugin.mail not in self.sign_ins.mail):
            title = MAIL[plugin.mail].title
            raise Refused(
                f'{title} sign-in is not set up on this server yet. The part "{title}" of loop\'s '
                "README says what whoever runs the server has to do."
            )
        if plugin.github and (self.sign_ins is None or self.sign_ins.github is None):
            raise Refused(
                'GitHub sign-in is not set up on this server yet. The part "Your own GitHub '
                "access\" of loop's README says what whoever runs the server has to do."
            )
        for name, one in plugin.connections.items():
            now = await self.connections.named(name)
            if now is None:
                args = {"name": name, "url": one.url, "links_to": one.links_to}
                if problem := await self.connecting.refusal(by, "add_connection", args):
                    raise Refused(f"The connection {name}: {problem}")
            elif there and self._is_ours(there, now):
                if not is_usable(one.url, self.connections.internal):
                    raise Refused(f"The connection {name} has an address that cannot be used.")
            elif now.url != one.url:
                raise Refused(f"There is a connection {name} to another address, {now.url}.")
        for name in plugin.skills:
            if not (there and name in there.has.skills):
                await self._is_same_skill(plugin, name)
        names = (await self.admin.shared.current()).names()
        for agent in plugin.agents:
            if missing := set(agent.skills) - set(names) - set(plugin.skills):
                raise Refused(f"The agent {agent.name} needs the skill {min(missing)}.")
            its = {*plugin.connections, *(["github"] if plugin.github else [])}
            ours = [tool for tool in agent.tools if tool.partition(":")[0] in its]
            await self.agents.check_tools([tool for tool in agent.tools if tool not in ours])

    async def _is_same_skill(self, plugin: Plugin, name: str) -> bool:
        """Whether the skill is here already. Raises Refused if it is another one."""
        skills, new = await self.admin.shared.current(), plugin.skills[name]
        if name not in skills.names() or skills.is_bundled(name):
            return False
        try:
            old = skills.load(name)
        except BadSkill:
            old = None
        sizes = {path: one.size for path, one in old.files.items()} if old else {}
        same = old and (old.text, old.description) == (new.text, new.description)
        if not same or sizes != {path: len(data) for path, data in new.files.items()}:
            raise Refused(f"There is another skill called {name} already. Remove that one first.")
        return True

    def _is_ours(self, there: Installed, connection: Connection) -> bool:
        return there.has.connections.get(connection.name) == str(connection.id)

    # What is shown before it is made

    async def preview(self, by: By, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            person, plugin, there = await self._check(by, tool_name, args)
            tools: dict[str, Any] = {}
            if tool_name == "install_plugin":
                text = await self._installing(plugin, self._answers(plugin, args, {}))
            elif tool_name == "update_plugin":
                text = await self._updating(person, plugin, there, args)
            elif tool_name == "remove_plugin":
                text = await self._removing(person, there, bool(args.get("keep_agents", True)))
            else:
                text, tools = await self._finishing(by, person, there)
        except Refused as error:
            raise NotPossible(str(error)) from None
        # The web application has room for all of it.
        if not isinstance(by, Person) and len(text) > MAX_SHOWN:
            raise NotPossible(
                "This plugin has too much text for one question here. Use the Plugins page of the "
                "web application instead."
            )
        return {"text": text, "version": _version(plugin, there), "tools": tools}

    async def _installing(self, plugin: Plugin, answers: Mapping[str, str]) -> str:
        parts = [describe(plugin, answers)]
        for name in plugin.connections:
            if await self.connections.named(name):
                parts.append(f"The connection {name} is there already, so it stays as it is.")
        for name in plugin.skills:
            if await self._is_same_skill(plugin, name):
                parts.append(f"The skill {name} is there already, so it stays as it is.")
        for one in plugin.agents:
            if plugin.filled(one, answers) and await self.agents.named(one.name):
                parts.append(
                    f"An agent called {one.name} is there already, so it stays and this one is not "
                    "added."
                )
        return "\n\n".join(parts)

    async def _updating(
        self, person: str, plugin: Plugin, there: Installed, args: dict[str, Any]
    ) -> str:
        answers = self._answers(plugin, args, there.answers)
        old = describe(there.plugin, there.answers)
        diff = changed_lines(old, describe(plugin, answers))
        parts = ["What changes (- goes, + is new):", *(diff or ["Only files of it."])]
        for name, kept in await self._connections_of(there):
            now, new = await self.connections.named(name), plugin.connections.get(name)
            if not kept and (new is None or _is_other(now, new)):
                what = "is connected anew" if new else "is removed"
                parts.append(f"The connection {name} {what}, so everyone's sign-ins for it go.")
        for name, new in plugin.skills.items():
            before = there.plugin.skills.get(name)
            if before and before.files != new.files:
                parts.append(f"Files of the skill {name} change: {_files(new.files)}")
        for name in there.has.skills:
            if name in plugin.skills and await self._is_edited_skill(there, name):
                parts.append(f"The skill {name} was changed here, so it stays as it is.")
        for one in there.plugin.agents:
            if (made := there.has.agents.get(one.name)) is None:
                continue
            agent = await self._agent(made)
            if agent and _made(agent) != made["made"]:
                parts.append(f"{agent.name} was changed here, so it stays as it is.")
            elif agent and not _may_renew(agent, person):
                parts.append(f"{agent.name} works by itself for {agent.saved_by}, so it stays.")
            elif agent and plugin.filled(one, answers) is None:
                parts.append(f"{agent.name} stays as it is. Remove the agent if you are done.")
        return "\n".join(parts)

    async def _removing(self, person: str, there: Installed, keep_agents: bool) -> str:
        plugin, parts = there.plugin, [f"{there.name} is gone then."]
        for name, kept in await self._connections_of(there):
            parts.append(
                f"The connection {name} stays, as another plugin needs it."
                if kept
                else f"The connection {name} is removed, with everyone's sign-ins for it. "
                f"{await self.connecting._who_has(name)}"
            )
        for name in there.has.skills:
            parts.append(f"The skill {name} is removed. {await self.admin.who_has(name)}")
        if there.mail and not await self._needs_mail(there):
            parts.append(
                f"Nobody can connect {MAIL[there.mail].title} any more, and everyone's sign-ins "
                "for it are deleted. Agents that new email there starts no longer work."
            )
        if plugin.github and not await self._needs_github(there):
            parts.append(
                "Nobody can connect GitHub any more, and everyone's sign-ins for it are deleted. "
                "Agents that new pull requests start no longer work. "
                f"{await self.connecting._who_has('github')}"
            )
        for agent in await self._agents_of(person, there):
            what = "stays, and can only do what it does without these" if keep_agents else "goes"
            parts.append(f"The agent {agent.name} {what}.")
        if plugin.agents and not parts[1:]:
            parts.append("Nothing else changes.")
        return "\n".join(parts)

    async def _finishing(self, by: By, person: str, there: Installed) -> tuple[str, dict[str, Any]]:
        """What to show, and the tools to save if they approve that."""
        plugin, parts, tools, elsewhere = there.plugin, [], {}, ""
        for name, one in plugin.connections.items():
            if await self.connections.named(name) is None:
                parts.append(f"The connection {name} to {one.url} is added again.")
        # Its tools are only known after that.
        if parts:
            return "\n".join(parts), {}
        for name, wanted in (await self._tools_left(there)).items():
            connection = await self.connections.named(name)
            args = {"name": name}
            for one, mode in wanted.items():
                args.setdefault(mode, []).append(one)
            text, tools[name] = await self.connecting._switching(connection, person, args)
            parts.append(text)
        for one, agent in await self._agents_left(person, there):
            args = await self._definition(there, one, agent)
            # Where its answers go is only clear in Slack.
            no_channel = isinstance(by, Person) and not by.channel
            if args["watch_repositories"] and no_channel and not agent:
                elsewhere = f"{one.name} can only be added in Slack. {_in_a_channel(plugin)}"
                continue
            # Those that this step switches on cannot be had yet.
            new = {f"{name}:{tool}" for name, some in tools.items() for tool in some}
            known = [tool for tool in args["tools"] if tool not in new]
            if problem := await self.agents.refusal(by, "save_agent", {**args, "tools": known}):
                raise Refused(f"The agent {one.name}: {problem}")
            shown = {key: args[key] for key in SHOWN if args[key]}
            parts.append(f"{'Changed' if agent else 'New'} agent {args['name']}\n{lines(shown)}")
        if not parts:
            raise Refused(elsewhere or f"Nothing is left to do for {there.name}.")
        return "\n\n".join(parts), tools

    # Making it

    async def make(self, run_id: UUID, call_id: str, tool_name: str, args: dict[str, Any]) -> str:
        """Make a change that was approved. The guard calls this once at most."""
        shown = await RunQueue(self.agents.pool).preview_of(run_id, call_id)
        return await self.change(run_id, tool_name, args, shown)

    async def change(self, by: By, tool_name: str, args: dict[str, Any], shown: Any) -> str:
        """shown: what preview() told when the person said yes."""
        person, plugin, there = await self._check(by, tool_name, args)
        if shown["version"] != _version(plugin, there):
            raise Refused("It was changed since they were asked. Look at it again.")
        if tool_name == "remove_plugin":
            await self._remove(by, person, there, bool(args.get("keep_agents", True)))
            return "Removed."
        if tool_name == "install_plugin":
            there = await self._install(by, person, plugin, self._answers(plugin, args, {}))
        elif tool_name == "update_plugin":
            there = await self._update(by, person, plugin, there, args)
        else:
            there = await self._finish(person, there, shown["tools"])
        if not await self._tools_left(there):
            await self._save_agents(by, person, there)
        left = await self.steps(person, (await self.plugins.installed())[plugin.name])
        said = {"install_plugin": "Installed", "update_plugin": "Updated"}.get(tool_name, "Done")
        return f"{said}. " + (
            "What is left: " + " ".join(f"{n}. {one.text}" for n, one in enumerate(left, 1))
            if left
            else "Everything is ready."
        )

    async def _install(
        self, by: By, person: str, plugin: Plugin, answers: Mapping[str, str]
    ) -> Installed:
        made, skills = {}, {}
        try:
            for name in plugin.connections:
                if await self.connections.named(name) is None:
                    made[name] = await self._connect(by, plugin, name)
            added = Added(connections={name: str(one.id) for name, one in made.items()})
            there = await self.plugins.install(plugin, answers, added, person)
            if plugin.github:
                await self.connections.bring_back_github()
        except Refused:
            for one in made.values():
                await self.connections.remove(one)
            raise
        for name, one in plugin.skills.items():
            if not await self._is_same_skill(plugin, name):
                await self.admin.upload(by, one, await self.admin.seen(name))
                skills[name] = await self.admin.seen(name)
        return await self._note(there, skills=skills)

    async def _connect(self, by: By, plugin: Plugin, name: str) -> Connection:
        one = plugin.connections[name]
        args = {"name": name, "url": one.url, "links_to": one.links_to}
        await self.connecting.change(by, "add_connection", args, {})
        return await self.connections.named(name)

    async def _update(
        self, by: By, person: str, plugin: Plugin, there: Installed, args: dict[str, Any]
    ) -> Installed:
        old, has = there.plugin, there.has
        connections, tools, skills = dict(has.connections), dict(has.tools), dict(has.skills)
        for name, kept in await self._connections_of(there):
            now, new = await self.connections.named(name), plugin.connections.get(name)
            if kept or (new and not _is_other(now, new)):
                continue
            await self.connections.remove(now)
            del connections[name]
            tools.pop(name, None)
        for name in plugin.connections:
            if (now := await self.connections.named(name)) is None:
                connections[name] = str((await self._connect(by, plugin, name)).id)
                tools.pop(name, None)
            elif gone := set(tools.get(name, ())) - set(plugin.connections[name].tools):
                # Only those that it had itself switched on.
                on = {one.name for one in await self.connections.approved(now)}
                await self.connections.switch(now, dict.fromkeys(gone & on), person)
                tools[name] = sorted(set(tools[name]) - gone)
        for name in old.skills:
            if name in skills and name not in plugin.skills:
                if not await self._is_edited_skill(there, name):
                    await self._remove_skill(by, name)
                del skills[name]
        for name, one in plugin.skills.items():
            if name in skills and await self._is_edited_skill(there, name):
                continue
            if name not in skills and await self._is_same_skill(plugin, name):
                continue
            await self.admin.upload(by, one, await self.admin.seen(name))
            skills[name] = await self.admin.seen(name)
        if there.mail and there.mail != plugin.mail and not await self._needs_mail(there):
            await self.sign_ins.end_mail(there.mail)
        if plugin.github:
            await self.connections.bring_back_github()
        elif old.github:
            await self._end_github(there)
        await self.plugins.update(there.id, plugin, self._answers(plugin, args, there.answers))
        now = (await self.plugins.installed())[there.name]
        return await self._note(now, connections=connections, tools=tools, skills=skills)

    async def _finish(self, person: str, there: Installed, tools: dict[str, Any]) -> Installed:
        connections = dict(there.has.connections)
        for name in there.plugin.connections:
            if await self.connections.named(name) is None:
                made = await self._connect(Person(person), there.plugin, name)
                connections[name] = str(made.id)
                there = await self._note(
                    there,
                    connections=connections,
                    tools={one: some for one, some in there.has.tools.items() if one != name},
                )
        for name, some in tools.items():
            await self.connections.switch(await self.connections.named(name), some, person)
            on = {**there.has.tools, name: sorted({*there.has.tools.get(name, ()), *some})}
            there = await self._note(there, tools=on)
        return there

    async def _save_agents(self, by: By, person: str, there: Installed) -> None:
        """What is refused stays as a step that is left."""
        for one, agent in await self._agents_left(person, there):
            args = await self._definition(there, one, agent)
            try:
                saved = await self.agents.save(by, args, keeps_channel=True)
            except Refused:
                continue
            made = {"id": str(saved.id), "made": _made(saved)}
            there = await self._note(there, agents={**there.has.agents, one.name: made})

    async def _remove(self, by: By, person: str, there: Installed, keep_agents: bool) -> None:
        for name, kept in await self._connections_of(there):
            if not kept:
                await self.connections.remove(await self.connections.named(name))
        now = (await self.admin.shared.current()).names()
        for name in there.has.skills:
            if name in now:
                await self._remove_skill(by, name)
        if there.mail and not await self._needs_mail(there) and self.sign_ins:
            await self.sign_ins.end_mail(there.mail)
        if there.plugin.github:
            await self._end_github(there)
        for agent in [] if keep_agents else await self._agents_of(person, there):
            await self.agents.remove(by, agent.name)
        await self.plugins.remove(there.id)

    async def _remove_skill(self, by: By, name: str) -> None:
        if (await self.admin.shared.current()).by_admin(name):
            seen = await self.admin.seen(name)
            await self.admin.save(by, "remove_skill", {"name": name}, seen)

    async def _note(self, there: Installed, **changes: Any) -> Installed:
        added = replace(there.has, **changes)
        await self.plugins.note(there.id, added)
        return (await self.plugins.installed())[there.name]

    # What is there, and what is left

    async def steps(self, person: str, there: Installed) -> list[Step]:
        """What is left to do, in this order. person: who looks."""
        plugin, found = there.plugin, []
        gone = [one for one in plugin.connections if await self.connections.named(one) is None]
        if gone:
            text = f"The connection {gone[0]} was removed. Finish the plugin to add it again."
            return [Step("finish", text)]
        tools = await self._tools_left(there)
        for name in tools:
            connection = await self.connections.named(name)
            if connection.sign_in == "none" or self.sign_ins is None:
                continue
            if person not in await self.sign_ins.connected(connection.service):
                text = f'Connect your own account at {name}, by sending me "connect {name}".'
                found.append(Step("account", text, connection.service))
        both = await self._agents_left(person, there)
        left = [one for one, _ in both]
        watching = [one for one, now in both if one.watch_repositories and not now]
        left = [one for one in left if one not in watching]
        if any(one.watch_inbox for one in left) and not await self.agents._has_inbox(person):
            services = [plugin.mail] if plugin.mail else sorted(MAIL)
            ways = " or ".join(f'"connect {one}"' for one in services)
            found.append(Step("inbox", f"Connect your inbox, by sending me {ways}.", services[0]))
        if tools or left:
            shown = [f"switch on {', '.join(some)}" for some in tools.values()]
            shown += [f"add the agent {one.name}" for one in left]
            found.append(Step("finish", f"Finish the plugin, to {' and '.join(shown)}."))
        if watching:
            if not await self.agents._has_github(person):
                text = 'Connect your own GitHub, by sending me "connect github".'
                found.append(Step("account", text, GITHUB))
            names = ", ".join(one.name for one in watching)
            text = f"Add the agent {names} in Slack. {_in_a_channel(plugin)}"
            found.append(Step("channel", text))
        return found

    async def _tools_left(self, there: Installed) -> dict[str, dict[str, str]]:
        """The tools it needs that were never switched on for it, and their modes."""
        found = {}
        for name, one in there.plugin.connections.items():
            connection = await self.connections.named(name)
            on = (
                {tool.name for tool in await self.connections.approved(connection)}
                if (connection)
                else set()
            )
            had = {*on, *there.has.tools.get(name, ())}
            if left := {tool: mode for tool, mode in one.tools.items() if tool not in had}:
                found[name] = left
        return found

    async def _agents_left(
        self, person: str, there: Installed
    ) -> list[tuple[Template, CustomAgent | None]]:
        """Those to add, and those to change as nobody else did, with how they are now."""
        found = []
        for one in there.plugin.agents:
            if there.plugin.filled(one, there.answers) is None:
                continue
            if one.name not in there.has.agents:
                # One of that name that was there before stays.
                if await self.agents.named(one.name) is None:
                    found.append((one, None))
                continue
            made = there.has.agents[one.name]
            agent = await self._agent(made)
            if agent is None or _made(agent) != made["made"] or not _may_renew(agent, person):
                continue
            if _digest(_fields(await self._definition(there, one, agent))) != made["made"]:
                found.append((one, agent))
        return found

    async def _definition(
        self, there: Installed, one: Template, agent: CustomAgent | None
    ) -> dict[str, Any]:
        """All that is to be saved for an agent. What the plugin does not set stays."""
        new = there.plugin.filled(one, there.answers)
        if agent is None:
            return new
        return {
            **new,
            "name": agent.name,
            "cron": agent.cron,
            "timezone": agent.timezone,
            "watch_repositories": new["watch_repositories"] or agent.watches,
            "runs_as": agent.runs_as,
        }

    async def _agent(self, made: Mapping[str, str] | None) -> CustomAgent | None:
        """By its id, as somebody may have given it another name."""
        if made is None:
            return None
        return next((one for one in await self.agents.all() if str(one.id) == made["id"]), None)

    async def _agents_of(self, person: str, there: Installed) -> list[CustomAgent]:
        found = [await self._agent(made) for made in there.has.agents.values()]
        # What someone has for their own email is theirs alone.
        return [one for one in found if one and one.is_shown_to(person)]

    async def _is_edited_skill(self, there: Installed, name: str) -> bool:
        return await self.admin.seen(name) != there.has.skills[name]

    async def _connections_of(self, there: Installed) -> list[tuple[str, bool]]:
        """Those that it added and that are still there, and whether another plugin needs them."""
        others = [
            one for name, one in (await self.plugins.installed()).items() if name != there.name
        ]
        found = []
        for name in there.has.connections:
            now = await self.connections.named(name)
            if now and self._is_ours(there, now):
                found.append((name, any(name in one.plugin.connections for one in others)))
        return found

    async def _needs_github(self, there: Installed) -> bool:
        others = (await self.plugins.installed()).items()
        return any(one.plugin.github for name, one in others if name != there.name)

    async def _end_github(self, there: Installed) -> None:
        connection = await self.connections.named(GITHUB)
        if connection and not await self._needs_github(there):
            await self.connections.remove(connection)

    async def _needs_mail(self, there: Installed) -> bool:
        """Whether another plugin needs the same mail service."""
        others = (await self.plugins.installed()).items()
        return any(one.mail == there.mail for name, one in others if name != there.name)


def describe(plugin: Plugin, answers: Mapping[str, str]) -> str:
    """All that it adds, as an admin approves it. What its author wrote stands in quotes or after
    a mark on each line, so that it cannot pass for loop's own words."""
    about = {"name": plugin.name, "version": plugin.version, "author": plugin.author}
    parts = [lines({key: one for key, one in {**about, "about": plugin.about}.items() if one})]
    if plugin.mail:
        mail = MAIL[plugin.mail]
        parts.append(
            f"Email: people can connect their {mail.title} inbox, each with their own sign-in at "
            f"{mail.company}. New email can then start an agent of theirs. loop never sends an "
            "email."
        )
    if plugin.github:
        parts.append(
            "GitHub: people can connect their GitHub, each with their own sign-in. Agents then "
            "read code, issues and pull requests as that person. They only read, until an admin "
            "switches on other tools."
        )
    for name, one in plugin.connections.items():
        text = (
            f"Connection {name}\nAddress: {value(one.url)}\nAgents that have it send it what their "
            "work needs, so only connect a service you trust."
        )
        if one.links_to == WHAT_IT_FINDS:
            text += "\nLinks to the pages that it finds stay in answers, wherever they lead."
        elif one.links_to:
            text += f"\nLinks to https://{one.links_to} stay in answers."
        text += "".join(f"\nTool {value(tool)}: {MODES[mode]}" for tool, mode in one.tools.items())
        if one.tools:
            text += "\nBefore these are switched on, you see what the service says about each one."
        parts.append(text)
    for name, one in plugin.skills.items():
        text = f"Skill {name}\n{lines({'description': one.description, 'text': one.text})}"
        if one.files:
            text += "\nOther files, which agents can read and run in the sandbox: "
            text += _files(one.files)
        parts.append(text)
    for one in plugin.agents:
        text = f"Agent {one.name}"
        if (made := plugin.filled(one, answers)) is None:
            text += ", only if you name repositories for it"
            made = one.model_dump()
        elif made["watch_repositories"]:
            text += (
                f", which starts with new pull requests in "
                f"{', '.join(made['watch_repositories'])}, reads them with your GitHub access, and "
                "writes to the Slack conversation where you add it"
            )
        if one.watch_inbox:
            text += ", which starts with new email to you"
        if one.without_notes:
            text += ", which never sees the notes about a person"
        shown = {"tools": made["tools"] or "none", "skills": made["skills"]}
        parts.append(f"{text}\n{lines({**shown, 'instructions': made['instructions']})}")
    if plugin.unused:
        parts.append(f"Also in it, but not used by loop: {'; '.join(plugin.unused)}")
    return "\n\n".join(parts)


def _is_other(now: Connection, new: Wanted) -> bool:
    return (now.url, now.links_to) != (new.url, new.links_to)


def _in_a_channel(plugin: Plugin) -> str:
    return f'Send me "finish the {plugin.name} plugin" in the channel that it should write to.'


def _files(files: Mapping[str, bytes]) -> str:
    return ", ".join(f"{value(path)} ({len(data)} bytes)" for path, data in sorted(files.items()))


def _may_renew(agent: CustomAgent, person: str) -> bool:
    """Whether this person can save a new version. One that works by itself has the access of
    whoever saved it, which must not become somebody else's."""
    by_itself = agent.cron or agent.watches or agent.watches_inbox
    return not by_itself or agent.saved_by == person


def _fields(definition: Mapping[str, Any]) -> dict[str, Any]:
    found = {name: definition[name] for name in FIELDS}
    if watched := definition.get("watch_repositories"):
        found["watch_repositories"] = sorted(watched)
    return {**found, "tools": sorted(set(found["tools"])), "skills": sorted(set(found["skills"]))}


def _made(agent: CustomAgent) -> str:
    """What tells whether somebody changed what the plugin set."""
    return _digest(
        _fields(
            {**vars(agent), "watch_inbox": agent.watches_inbox, "watch_repositories": agent.watches}
        )
    )


def _digest(of: Any) -> str:
    return hashlib.sha256(json.dumps(of, sort_keys=True, default=str).encode()).hexdigest()


def _version(plugin: Plugin, there: Installed | None) -> str:
    """What tells whether a change is still the one that the person saw."""
    now = there and [there.id, there.plugin.hash, there.answers, there.added]
    return _digest([plugin.hash, now])


def plugin_tools(admin: PluginAdmin) -> list[BaseTool]:
    async def make(runtime: ToolRuntime, tool_name: str, args: dict[str, Any]) -> str:
        try:
            run_id = current_run_id(runtime)
            return clean(await admin.make(run_id, runtime.tool_call_id, tool_name, args))
        except Refused as error:
            return f"Not done: {error}"

    @tool
    async def list_plugins() -> str:
        """List the plugins that are installed here, and those that an admin can install."""
        there = await admin.plugins.installed()
        shown = []
        for name, one in (await admin.plugins.listed()).items():
            shown.append(f"- {name}{_state(one, there.get(name))}{_told(one, there.get(name))}")
        return "\n".join(shown)

    @tool
    async def show_plugin(name: str, runtime: ToolRuntime) -> str:
        """Show all that a plugin adds, the questions to ask before it is installed, and, if it is
        installed, what is left to do for this person.

        Args:
            name: One of list_plugins.
        """
        run_id = current_run_id(runtime)
        there = (await admin.plugins.installed()).get(name)
        listed = (await admin.plugins.listed()).get(name)
        if listed is None and there is None:
            return f"There is no plugin {name}."
        if listed and listed.added_by:
            # Somebody else wrote it, and maybe no admin has read it yet.
            async with admin.agents.pool.connection() as conn:
                await note_outside_text(conn, run_id)
        plugin = there.plugin if there else listed.plugin
        shown = [describe(plugin, there.answers if there else {})]
        if there is None:
            shown += [f"Ask first, for {one.key}: {one.ask}" for one in plugin.questions]
        elif open := [one for one in plugin.questions if not there.answers.get(one.key)]:
            shown += [f"Not answered yet, {one.key}: {one.ask}" for one in open]
        if there:
            person = await admin.agents.person_of(run_id)
            left = await admin.steps(person, there)
            shown += [f"Left to do: {one.text}" for one in left] or ["Everything is ready."]
            if listed and listed.plugin.hash != plugin.hash:
                shown.append("There is another version of it, for update_plugin.")
        return clean("\n\n".join(shown))

    @tool
    async def install_plugin(
        name: str, runtime: ToolRuntime, answers: dict[str, str] | None = None
    ) -> str:
        """Install a plugin. Only admins can. They see all that it adds and approve it.

        Args:
            name: One of list_plugins.
            answers: Their answers to the questions in show_plugin, by the name of each. Never
                make one up.
        """
        return await make(runtime, "install_plugin", {"name": name, "answers": answers or {}})

    @tool
    async def finish_plugin(name: str, runtime: ToolRuntime) -> str:
        """Do what is left for a plugin once the admin has connected their accounts: switch on its
        tools and add its agents. Only admins can. They see each tool in full and approve it."""
        return await make(runtime, "finish_plugin", {"name": name})

    @tool
    async def update_plugin(
        name: str, runtime: ToolRuntime, answers: dict[str, str] | None = None
    ) -> str:
        """Move a plugin to the version that is there now, or change answers to its questions. Only
        admins can. They see what changes
        and approve it. What somebody changed here stays.

        Args:
            name: One of list_plugins.
            answers: Only answers to new questions, or those to change.
        """
        return await make(runtime, "update_plugin", {"name": name, "answers": answers or {}})

    @tool
    async def remove_plugin(name: str, keep_agents: bool, runtime: ToolRuntime) -> str:
        """Remove a plugin with its connections, skills and sign-ins. Only admins can, and they
        approve it.

        Args:
            name: One of list_plugins.
            keep_agents: Whether its agents stay. Ask the admin if they did not say.
        """
        return await make(runtime, "remove_plugin", {"name": name, "keep_agents": keep_agents})

    return [
        list_plugins,
        show_plugin,
        install_plugin,
        finish_plugin,
        update_plugin,
        remove_plugin,
    ]


def _state(one: Listed, there: Installed | None) -> str:
    if there is None:
        return " (not installed)"
    newer = one.plugin.hash != there.plugin.hash
    return " (installed, and there is another version)" if newer else " (installed)"


def _told(one: Listed, there: Installed | None) -> str:
    """Nobody here has read what an uploaded plugin says until it is installed."""
    if one.added_by and there is None:
        return f": uploaded by {one.added_by}"
    return f": {one.plugin.title}. {one.plugin.about}"


def make_plugin_admin(
    admins: Admin | None, connecting: ConnectionAdmin | None, agents: CustomAgents
) -> PluginAdmin | None:
    """None without a place for what plugins bring, such as when scoring."""
    return PluginAdmin(admins, connecting, agents) if admins and connecting else None
