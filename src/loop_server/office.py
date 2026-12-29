"""What people change for the whole team in the web application: skills, connections, roles, what
loop itself does and what may be spent.

The rules are those for the same changes by asking loop in Slack, and so are the words. Each change
is first shown in full. It is made once the person agrees, if it would still be the same then.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg.rows import class_row

from loop_server.admin import Admin, Itself, Rules
from loop_server.config import Settings
from loop_server.connection_admin import SIGN_INS, ConnectionAdmin
from loop_server.connections import MODES, Connection, Connections, of_connection
from loop_server.custom import Person, Refused
from loop_server.desk import Change, Choice, Desk, Review
from loop_server.guard import NotPossible
from loop_server.roles import ROLES
from loop_server.skills import BadSkill
from loop_server.traces import ITSELF
from loop_server.tuning import LIMITS, dollars
from loop_server.visits import Visitor
from loop_server.wording import changed_lines

OFF = "off"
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
    "offer_email_change": ("Suggest this to {person}", "Suggest it"),
    "answer_email_offer": ("Change the agent for your email", "Answer"),
}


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
    files: tuple[str, ...] = ()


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


@dataclass(frozen=True)
class Link:
    """A connection to another system."""

    connection: Connection
    sign_in: str
    agents: list[str]
    tools: list[Tool]
    # Why the tools that are off are not known.
    problem: str = ""


class Office:
    def __init__(self, desk: Desk, settings: Settings, connections: Connections) -> None:
        self.desk, self.agents, self.pool = desk, desk.agents, desk.pool
        self.settings = settings
        self.connections = connections
        self.shared = self.agents.skills
        self.admin = Admin(self.pool, self.shared, settings.assistant_skills)
        self.connecting = ConnectionAdmin(connections, self.agents)
        self.rules = Rules(self.agents, self.admin, self.connecting, desk.model_admin)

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
            name, found.description, "", agents, who, at, found.text, tuple(sorted(found.files))
        )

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
            models=await self.desk.usable(own or model) if visitor.is_admin else [],
        )

    async def links(self) -> list[Link]:
        return [await self._link(one) for one in await self.connections.all()]

    async def link(self, visitor: Visitor, name: str) -> Link:
        """With the tools that are off too, for an admin who is signed in there."""
        connection = await self.connections.named(name)
        if connection is None:
            raise Refused(f"There is no connection {name}.")
        found = await self._link(connection)
        if not visitor.is_admin:
            return found
        try:
            offered = await self.connecting.offered(connection, visitor.person)
        except Refused as error:
            return Link(connection, found.sign_in, found.agents, found.tools, str(error))
        on, tools = {one.name: one for one in found.tools}, []
        for tool in offered.values():
            there = on.pop(tool.name, None)
            tools.append(
                Tool(
                    name=tool.name,
                    about=(there and there.about) or tool.description or "",
                    mode=there.mode if there else OFF,
                    set_by=there.set_by if there else "",
                    only_reads=bool(tool.annotations and tool.annotations.read_only_hint),
                    has_changed=bool(there and there.has_changed),
                    is_there=True,
                )
            )
        gone = [Tool(**{**vars(one), "is_there": False}) for one in on.values()]
        tools = sorted([*tools, *gone], key=lambda one: (one.mode == OFF, one.name))
        return Link(connection, found.sign_in, found.agents, tools)

    async def _link(self, connection: Connection) -> Link:
        tools = [
            Tool(
                name=one.name,
                about=one.tool.get("description") or "",
                # One that the service changed is off until an admin looks at it again.
                mode=OFF if one.changed_to else one.mode,
                set_by=one.set_by,
                only_reads=False,
                has_changed=one.changed_to is not None,
                is_there=True,
            )
            for one in await self.connections.approved(connection)
        ]
        agents = [
            agent.name
            for agent in await self.agents.all()
            if agent.is_shown_to(None) and any(of_connection(t, connection) for t in agent.tools)
        ]
        how = SIGN_INS[connection.sign_in].format(name=connection.name)
        return Link(connection, how.partition(",")[0], agents, tools)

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
        elif change == "offer_email_change":
            await self.rules.offers.make(by, args)
        elif change == "answer_email_offer":
            await self.rules.offers.decide(by, args["agree"], shown)
        else:
            return await self.connecting.change(by, change, args, shown)
        return ""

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


def wanted(tools: Sequence[Tool], form: Mapping[str, list[str]]) -> dict[str, list[str]]:
    """Which tools somebody switched to what, by the fields that their page has for each."""
    found: dict[str, list[str]] = {mode: [] for mode in (*MODES, OFF)}
    for tool in tools:
        mode = (form.get(f"mode:{tool.name}") or [tool.mode])[0]
        if mode != tool.mode and mode in found:
            found[mode].append(tool.name)
    return {mode: names for mode, names in found.items() if names}


def _digest(shown: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(shown, sort_keys=True, default=str).encode()).hexdigest()
