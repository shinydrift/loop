"""What people change for the whole team in the web application: skills, connections, roles, what
loop itself does and what may be spent.

The rules are those for the same changes by asking loop in Slack, and so are the words. Each change
is first shown in full. It is made once the person agrees, if it would still be the same then.
"""

import asyncio
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg.rows import class_row

from loop_server.admin import Admin, Itself
from loop_server.config import Settings
from loop_server.connection_admin import SIGN_INS, ConnectionAdmin
from loop_server.connections import MODES, Connection, Connections, is_of, kept
from loop_server.custom import Person, Refused
from loop_server.db import SHIPPED
from loop_server.desk import Change, Choice, Desk, Review
from loop_server.guard import NotPossible
from loop_server.plugin_admin import CHANGES as PLUGIN_CHANGES
from loop_server.plugin_admin import PluginAdmin, Step, describe
from loop_server.plugins import BadPlugin, Installed, Listed, Plugin, read_plugin
from loop_server.roles import ROLES
from loop_server.rules import Rules
from loop_server.signin import GITHUB
from loop_server.skills import MAIN, BadSkill, File, Header, Package, as_file
from loop_server.toolbox import SETS
from loop_server.traces import ITSELF
from loop_server.tuning import LIMITS, dollars
from loop_server.visits import Visitor
from loop_server.wording import changed_lines, label

OFF = "off"
CHANGED_MEANWHILE = "Somebody else changed this since you opened the page. Look at it again."
# What each role may do, in the order of ROLES.
MAY = dict(
    zip(
        ROLES,
        (
            "Changes everything here, sees all conversations and gives roles",
            "Adds agents and changes their own",
            "Uses every agent",
        ),
        strict=True,
    )
)
# What is shown before each change. Those that are not here need no other title than their name.
TITLES = {
    "save_skill": ("Save the skill {name}", "Save it"),
    "remove_skill": ("Remove the skill {name}", "Remove it"),
    "change_loop": ("Change what loop does for everyone", "Save it"),
    "choose_model": ("Change the model", "Change it"),
    "change_limits": ("Change the spending limits", "Change them"),
    "set_role": ("Change the role of {person}", "Give this role"),
    "add_connection": ("Connect {name}", "Connect it"),
    "remove_connection": ("Remove {name}", "Remove it"),
    "switch_connection_tools": ("Switch tools of {name}", "Save it"),
    "install_plugin": ("Install the plugin {name}", "Install it"),
    "finish_plugin": ("Finish the plugin {name}", "Switch it on"),
    "update_plugin": ("Update the plugin {name}", "Update it"),
    "remove_plugin": ("Remove the plugin {name}", "Remove it"),
    "answer_email_offer": ("Change the agent for your email", "Answer"),
}


# In place of a kind of sign-in, for the tools that loop brings.
BUILT_IN = "built_in"


@dataclass(frozen=True)
class SkillRow:
    name: str
    description: str
    problem: str
    agents: list[str]
    # Who wrote it, or nobody if it is in the server's folder.
    saved_by: str
    saved_at: datetime | None
    text: str = ""
    files: Mapping[str, File] = field(default_factory=dict)
    left_out: tuple[str, ...] = ()
    header: Header = field(default_factory=Header)
    # Whether agents that have it can run code because of it.
    brings_code: bool = False
    # Goes along with a change, so that it does not undo one that somebody made meanwhile.
    seen: str = ""


@dataclass(frozen=True)
class Colleague:
    person: str
    role: str
    given_by: str
    last_at: datetime | None


@dataclass(frozen=True)
class Limit:
    name: str
    what: str
    now: str
    default: str


@dataclass(frozen=True)
class House:
    """What counts for everyone."""

    itself: Itself
    skills: list[Choice]
    limits: list[Limit]
    model: str
    own_model: str
    default_model: str
    models: list[str]
    about_models: dict[str, str]
    # By what can be changed, as for a skill.
    seen: dict[str, str]


@dataclass(frozen=True)
class Tool:
    """A tool of a connection, as an admin can switch it."""

    name: str
    about: str
    mode: str
    set_by: str
    # The service says that it only reads. Empty if the service was not asked just now.
    only_reads: bool
    has_changed: bool
    is_there: bool
    # What it takes, as agents are told, and what tells whether all that they are told is the same
    # later on.
    takes: str = ""
    seen: str = ""

    @property
    def title(self) -> str:
        return label(self.name)


@dataclass(frozen=True)
class Link:
    """A connection to another system, or a set of tools that loop brings."""

    connection: Connection
    sign_in: str
    agents: list[str]
    tools: list[Tool]
    # Why the tools that are off are not known.
    problem: str = ""
    about: str = ""
    group: str = ""
    # Whether this server has what they need.
    is_ready: bool = True
    # What an admin can choose for each tool, besides off.
    modes: tuple[str, ...] = tuple(MODES)

    @property
    def is_own(self) -> bool:
        """Whether loop brings these tools."""
        return self.connection.sign_in == BUILT_IN

    @property
    def title(self) -> str:
        return SETS[self.connection.name].title if self.is_own else self.connection.title

    @property
    def can_go(self) -> bool:
        return self.connection.sign_in not in (BUILT_IN, GITHUB)


@dataclass(frozen=True)
class PluginRow:
    """A plugin, as it is installed or else as it can be."""

    plugin: Plugin
    added_by: str
    installed: Installed | None
    # Whether there is another version than the one that is installed.
    is_newer: bool
    # What is left to do for whoever looks.
    steps: list[Step]
    # All that it adds.
    text: str = ""
    # The plugin with its other version, which may ask for more.
    other: Plugin | None = None


class Office:
    def __init__(self, desk: Desk, settings: Settings, connections: Connections) -> None:
        self.desk, self.agents, self.pool = desk, desk.agents, desk.pool
        self.settings = settings
        self.connections = connections
        self.shared = self.agents.skills
        self.admin = Admin(self.pool, self.shared, settings.assistant_skills)
        self.connecting = ConnectionAdmin(connections, self.agents)
        self.plugging = PluginAdmin(self.admin, self.connecting, self.agents)
        self.rules = Rules(
            self.agents, self.admin, self.connecting, desk.model_admin, self.plugging
        )

    # What the pages show.

    async def skills(self, visitor: Visitor) -> list[SkillRow]:
        names = (await self.shared.current()).names()
        rows = [await self.skill(visitor, name) for name in names]
        return [row for row in rows if row]

    async def skill(self, visitor: Visitor, name: str) -> SkillRow | None:
        now = await self.shared.current()
        written = now.by_admin(name)
        if written is None and name not in now.names():
            return None
        agents = [
            agent.name
            for agent in await self.agents.all()
            if name in agent.skills and agent.is_shown_to(visitor.person)
        ]
        if name in (await self.admin.itself()).skills:
            agents.insert(0, ITSELF)
        who, at = (written.saved_by, written.created_at) if written else ("", None)
        try:
            found = now.load(name)
        except BadSkill as error:
            return SkillRow(name, "", str(error), agents, who, at)
        return SkillRow(
            *(name, found.description, "", agents, who, at, found.text),
            files=dict(sorted(found.files.items())),
            left_out=tuple(found.left_out),
            header=found.header,
            brings_code=found.brings_code,
            seen=await self.admin.seen(name),
        )

    async def skill_file(self, name: str, path: str) -> bytes | None:
        """What is in one file of a skill, for anybody who gets in."""
        try:
            skill = (await self.shared.current()).load(name)
        except BadSkill:
            return None
        if path == MAIN:
            return as_file(skill).encode()
        return (await self.shared.contents(skill, path)).get(path)

    async def upload_skill(self, visitor: Visitor, package: Package, seen: str = "none") -> None:
        await self.admin.upload(Person(visitor.person), package, seen)

    async def change_skill_files(
        self,
        visitor: Visitor,
        name: str,
        changes: Mapping[str, bytes | None],
        seen: str | None = None,
    ) -> None:
        await self.admin.change_files(Person(visitor.person), name, changes, seen)

    async def people(self, visitor: Visitor) -> list[Colleague]:
        """Everyone who has a role, and for admins also those who only use loop."""
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(Colleague))
            await cur.execute(
                """
                with used as (
                    select requested_by as person, max(created_at) as last_at from runs
                    where requested_by is not null and purpose is null group by 1
                )
                select coalesce(r.person, u.person) as person, coalesce(r.role, 'member') as role,
                       coalesce(r.given_by, '') as given_by,
                       case when %(is_admin)s then u.last_at end as last_at
                from roles r full join used u on u.person = r.person
                where (r.person is not null or %(is_admin)s) and not exists (
                    select 1 from leavers l where l.person = coalesce(r.person, u.person))
                order by array_position(%(roles)s, coalesce(r.role, 'member')), person
                """,
                {"is_admin": visitor.is_admin, "roles": list(ROLES)},
            )
            return await cur.fetchall()

    async def house(self, visitor: Visitor) -> House:
        itself = await self.admin.itself()
        limits = await self.desk.model_admin.limits()
        model = self.settings.model
        own = (await self.desk.tuning.models()).get(None, "")
        usable = await self.desk.usable(own or model) if visitor.is_admin else []
        return House(
            itself=itself,
            skills=await self.desk.skills_to_pick(list(itself.skills)),
            limits=[
                Limit(word, what, dollars(limits[name]), dollars(getattr(self.settings, name)))
                for word, (name, what) in LIMITS.items()
            ],
            model=own or model,
            own_model=own,
            default_model=model,
            models=usable,
            about_models=self.desk.about_models(usable) if usable else {},
            seen={
                "loop": await self.admin.seen(),
                "limits": await self.desk.model_admin.seen_limits(),
                "model": own or model,
            },
        )

    async def plugins(self, visitor: Visitor) -> list[PluginRow]:
        listed = await self.plugging.plugins.listed()
        there = await self.plugging.plugins.installed()
        names = [*there, *(name for name in listed if name not in there)]
        return [await self._plugin(visitor, listed.get(name), there.get(name)) for name in names]

    async def plugin(self, visitor: Visitor, name: str) -> PluginRow | None:
        listed = (await self.plugging.plugins.listed()).get(name)
        there = (await self.plugging.plugins.installed()).get(name)
        return await self._plugin(visitor, listed, there) if listed or there else None

    async def _plugin(
        self, visitor: Visitor, listed: Listed | None, there: Installed | None
    ) -> PluginRow:
        plugin = there.plugin if there else listed.plugin
        is_newer = bool(there and listed and listed.plugin.hash != plugin.hash)
        return PluginRow(
            plugin=plugin,
            added_by=listed.added_by if listed else "",
            installed=there,
            is_newer=is_newer,
            steps=await self.plugging.steps(visitor.person, there) if there else [],
            text=describe(plugin, there.answers if there else {}),
            other=listed.plugin if is_newer else None,
        )

    async def links(self) -> list[Link]:
        """All tools that there are, in the same order as where an agent is given them."""
        links = [await self._link(one) for one in await self.connections.all()]
        links.sort(key=lambda one: one.connection.name != "github")
        own = [await self._own(name) for name in SETS]
        first = [one for one in links if one.connection.name == "github"]
        return [*first, *own, *links[len(first) :]]

    async def _own(self, name: str) -> Link:
        one, needs = SETS[name], SETS[name].needs
        tools = [
            Tool(
                name=tool.name,
                about=tool.about,
                mode=tool.mode,
                set_by=tool.set_by,
                only_reads=tool.only_reads,
                has_changed=False,
                is_there=True,
                takes=tool.takes,
                seen=_digest({"tool": tool.calls}),
            )
            for tool in await self.agents.toolbox.tools(name)
        ]
        # In place of a connection, so that everything about both is the same.
        itself = Connection(UUID(int=0), name, "", BUILT_IN, None, ITSELF)
        agents = await self._agents_with(name)
        return Link(
            *(itself, "part of loop", agents, tools),
            about=one.about,
            group=one.group,
            is_ready=not needs or bool(getattr(self.settings, needs)),
            modes=tuple(one.modes),
        )

    async def _agents_with(self, name: str) -> list[str]:
        return [
            agent.name
            for agent in await self.agents.all()
            if agent.is_shown_to(None) and any(is_of(one, name) for one in agent.tools)
        ]

    async def link(self, visitor: Visitor, name: str) -> Link:
        """With the tools that are off too, for an admin who is signed in there."""
        if name in SETS:
            return await self._own(name)
        connection = await self.connections.named(name)
        if connection is None:
            raise Refused(f"There is no connection {name}.")
        found = await self._link(connection)
        if not visitor.is_admin:
            return found
        try:
            offered = await self.connecting.offered(connection, visitor.person)
        except Refused as error:
            return replace(found, problem=str(error))
        on, tools = {one.name: one for one in found.tools}, []
        for tool in offered.values():
            there, seen = on.pop(tool.name, None), _digest(kept(tool))
            # Also before an agent's work brings that to light.
            is_other = bool(there and (there.has_changed or there.seen != seen))
            is_other = is_other and there.set_by != SHIPPED
            tools.append(
                Tool(
                    name=tool.name,
                    # As it is now, as that is what a yes is for.
                    about=tool.description or "",
                    mode=there.mode if there and not is_other else OFF,
                    set_by=there.set_by if there else "",
                    only_reads=bool(tool.annotations and tool.annotations.read_only_hint),
                    has_changed=is_other,
                    is_there=True,
                    takes=_takes(kept(tool)),
                    seen=seen,
                )
            )
        gone = [Tool(**{**vars(one), "is_there": False}) for one in on.values()]
        tools = sorted([*tools, *gone], key=lambda one: (one.mode == OFF, one.name))
        return replace(found, tools=tools)

    async def _link(self, connection: Connection) -> Link:
        tools = [
            Tool(
                name=one.name,
                about=one.tool.get("description") or "",
                # One that the service changed is off until an admin looks at it again.
                mode=OFF if one.changed_to else one.mode,
                set_by=one.set_by,
                only_reads=one.is_shipped,
                has_changed=one.changed_to is not None,
                is_there=True,
                takes=_takes(one.tool),
                seen=_digest(one.tool),
            )
            for one in await self.connections.approved(connection)
        ]
        agents = await self._agents_with(connection.name)
        how = SIGN_INS[connection.sign_in].format(name=connection.name)
        return Link(
            *(connection, how.partition(",")[0], agents, tools),
            about=connection.about,
            group=connection.title,
        )

    # What people change. All of it raises Refused.

    async def review(
        self, visitor: Visitor, change: str, args: dict[str, Any]
    ) -> tuple[Review, str]:
        """The change in full, and what tells whether it is still the same later on."""
        shown = await self._look(visitor, change, args)
        title, button = TITLES[change]
        words = {name: one for name, one in args.items() if isinstance(one, str)}
        changes, text = await self._in_parts(change, args), shown["text"]
        if changes:
            text = await self._besides(change, args)
        review = Review(title.format(**{"name": "", "person": "", **words}), button, changes, text)
        return review, _digest(shown)

    async def make(self, visitor: Visitor, change: str, args: dict[str, Any], seen: str) -> str:
        shown, by = await self._look(visitor, change, args), Person(visitor.person)
        if _digest(shown) != seen:
            raise Refused("Something about this changed since you looked at it. Look at it again.")
        if change in ("save_skill", "remove_skill", "change_loop"):
            await self.admin.save(by, change, args, shown["version"])
        elif change in ("choose_model", "change_limits"):
            await self.desk.model_admin.change(by, change, args, shown["version"])
        elif change == "set_role":
            await self.agents.give_role(by, args)
        elif change == "answer_email_offer":
            await self.rules.offers.decide(by, args["agree"], shown)
        elif change in PLUGIN_CHANGES:
            return await self.plugging.change(by, change, args, shown)
        else:
            return await self.connecting.change(by, change, args, shown)
        return ""

    async def save(self, visitor: Visitor, change: str, args: dict[str, Any], seen: str) -> None:
        """Without another look, for a page that saves what somebody edits. seen: what the page
        had to tell what it showed."""
        shown, by = await self._look(visitor, change, args), Person(visitor.person)
        if shown["version"] != seen:
            raise Refused(CHANGED_MEANWHILE)
        if change in ("save_skill", "change_loop"):
            await self.admin.save(by, change, args, seen)
        else:
            await self.desk.model_admin.change(by, change, args, seen)

    async def switch(
        self, visitor: Visitor, connection: str, tool: str, mode: str, seen: str
    ) -> None:
        """One tool of a connection. seen: what tells what the page showed about it."""
        if mode not in (*MODES, OFF):
            raise Refused("There is no such choice.")
        change, args = "switch_connection_tools", {"name": connection, mode: [tool]}
        shown = await self._look(visitor, change, args)
        # Nobody should let agents use a tool that is not the one they read about.
        if (new := shown.get("tools", {}).get(tool)) and _digest(new["tool"]) != seen:
            raise Refused("The service changed this tool since you opened the page. Look again.")
        await self.connecting.change(Person(visitor.person), change, args, shown)

    async def upload_plugin(self, visitor: Visitor, files: Mapping[str, bytes]) -> str:
        """Put a plugin into the list. It does nothing until an admin installs it, or updates to
        it. Returns its name."""
        self._only_admins(visitor)
        try:
            plugin = await asyncio.to_thread(read_plugin, files)
        except BadPlugin as error:
            raise Refused(str(error)) from None
        await self.plugging.plugins.upload(plugin, visitor.person)
        return plugin.name

    async def drop_plugin(self, visitor: Visitor, name: str) -> None:
        """Take one that somebody uploaded off the list. One that is installed goes on working."""
        self._only_admins(visitor)
        if not await self.plugging.plugins.drop_upload(name):
            raise Refused("Nobody uploaded a plugin of that name.")

    @staticmethod
    def _only_admins(visitor: Visitor) -> None:
        if not visitor.is_admin:
            raise Refused("Only an admin can change plugins.")

    async def _look(self, visitor: Visitor, change: str, args: dict[str, Any]) -> dict[str, Any]:
        by = Person(visitor.person)
        if problem := await self.rules.refusal(by, change, args):
            raise Refused(problem)
        if change == "set_role":
            role = await self.agents.roles.of(args["person"])
            if role == args["role"]:
                raise Refused(f"{args['person']} has this role already.")
            text = f"{args['person']}: {role} → {args['role']}\n{MAY[args['role']]}."
            return {"text": text}
        try:
            return await self.rules.preview(by, change, args)
        except NotPossible as error:
            raise Refused(str(error)) from None

    async def _in_parts(self, change: str, args: dict[str, Any]) -> list[Change]:
        """Before and after next to each other, for what has long texts."""
        if change == "save_skill":
            skills = await self.shared.current()
            try:
                old = skills.load(args["name"])
            except BadSkill:
                return []
            pairs = [("Description", old.description, args["description"].strip())]
            texts = [("Text", old.text, args["text"].strip())]
        elif change == "change_loop":
            old = await self.admin.itself()
            now, new = sorted(old.skills), sorted(set(args["skills"]))
            pairs = [("Skills", ", ".join(now) or "None", ", ".join(new) or "None")]
            texts = [("What loop should do for everyone", old.wishes, args["wishes"].strip())]
        else:
            return []
        found = [
            Change(what, lines=lines)
            for what, old, new in texts
            if (lines := changed_lines(old, new))
        ]
        found += [Change(what, old, new) for what, old, new in pairs if old != new]
        if not found:
            raise Refused("Nothing is different from what is saved.")
        return found

    async def _besides(self, change: str, args: dict[str, Any]) -> str:
        return await self.admin.who_has(args["name"]) if change == "save_skill" else ""


def _takes(told: Mapping[str, Any]) -> str:
    return json.dumps(told.get("inputSchema") or {}, ensure_ascii=False, indent=1)


def _digest(shown: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(shown, sort_keys=True, default=str).encode()).hexdigest()
