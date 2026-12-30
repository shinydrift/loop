"""Agents as people see and change them in the web application.

The rules are those of custom.py, manage.py, tuning.py and knowledge.py, the same as for changes
that people ask loop for. Here is what the pages show, and how what someone filled in becomes such a
change. Before a change to what an agent does, they see it once more in full.
"""

import asyncio
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from psycopg_pool import AsyncConnectionPool

from loop_server.config import Settings
from loop_server.connections import GITHUB_ABOUT, MODES
from loop_server.custom import PREFIX, CustomAgent, CustomAgents, Person, Refused, warning
from loop_server.knowledge import Changes, Entry, Knowledge, one_line
from loop_server.looks import COLORS, ICONS, set_look
from loop_server.loom import Loom, Unavailable, make_loom
from loop_server.manage import Manage, to_save
from loop_server.models import Models
from loop_server.people import as_person
from loop_server.services import title_of
from loop_server.signin import GITHUB
from loop_server.skills import Skills
from loop_server.toolbox import OFF, SETS, ToolSet
from loop_server.traces import ITSELF
from loop_server.tuning import Tuning, TuningAdmin
from loop_server.visits import Visitor
from loop_server.wording import changed_lines, label

log = logging.getLogger(__name__)

DAYS = {
    "*": "Every day",
    "1-5": "Weekdays",
    "1": "Mondays",
    "2": "Tuesdays",
    "3": "Wednesdays",
    "4": "Thursdays",
    "5": "Fridays",
    "6": "Saturdays",
    "0": "Sundays",
}
AS_IT_IS = "as-it-is"
DIRECT = "Your direct messages with loop"
# What can start an agent, besides a question: a time, a new pull request, or an email to its owner.
SCHEDULE, PULLS, INBOX = "schedule", "pulls", "inbox"
CHANGED_MEANWHILE = "Someone changed this agent since you opened the page. Look at it again."

_RUNS = f"""
    select v.agent_id, count(*) as runs, count(*) filter (where r.status = 'failed') as failed
    from runs r left join custom_agent_versions v on r.agent = '{PREFIX}' || v.id
    where r.created_at > now() - interval '7 days' and r.purpose is null
      and (r.agent = 'assistant' or v.id is not null) and (%s or r.requested_by = %s)
    group by v.agent_id
"""


@dataclass(frozen=True)
class Row:
    """An agent in the list. Without the agent, it is loop itself."""

    name: str
    does: str
    owner: str
    starts: str
    model: str
    runs: int
    failed: int
    agent: CustomAgent | None = None
    can_change: bool = False
    trouble: str = ""


@dataclass(frozen=True)
class Choice:
    """A tool or a skill that an agent can be given."""

    name: str
    title: str
    about: str
    rule: str
    is_on: bool
    # The system that a tool is listed under.
    group: str = ""


@dataclass(frozen=True)
class Change:
    what: str
    now: str = ""
    then: str = ""
    # In place of the two, for a long text.
    lines: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Version:
    number: int
    what: str
    saved_by: str
    at: datetime
    changes: list[Change]


@dataclass(frozen=True)
class Place:
    """A Slack channel that answers can go to."""

    channel: str
    label: str


@dataclass(frozen=True)
class Page:
    """Everything about one agent."""

    row: Row
    args: dict[str, Any]
    tools: list[Choice]
    skills: list[Choice]
    triggers: list[str]
    days: str
    time: str
    timezone: str
    repositories: str
    runs_as: str
    # Where its answers go now, and where else this person can have them.
    channel: str
    places: list[Place]
    versions: list[Version]
    # None if they could not be loaded, or are not kept on this server.
    knows: list[Entry] | None
    keeps_knowledge: bool
    # The models to choose from. Empty for those who may not.
    models: list[str]
    default_model: str
    own_model: str
    # What choosing each of them means, first of all what it costs.
    about_models: dict[str, str]
    # What to know about its tools when strangers can start it.
    warning: str

    @property
    def agent(self) -> CustomAgent:
        return self.row.agent


@dataclass(frozen=True)
class Review:
    """A change that waits for the yes of whoever asked for it."""

    title: str
    button: str
    changes: list[Change] = field(default_factory=list)
    text: str = ""


class Desk:
    def __init__(
        self,
        pool: AsyncConnectionPool,
        settings: Settings,
        skills: Skills | None,
        models: Models,
        knowledge: Knowledge | None,
    ) -> None:
        self.pool = pool
        self.settings = settings
        self.agents = CustomAgents(pool, skills, _loom(settings))
        self.manage = Manage(self.agents)
        self.tuning = Tuning(pool)
        self.models = models
        self.model_admin = TuningAdmin(self.tuning, self.agents, models)
        self.changes = Changes(pool, knowledge) if knowledge else None

    # What the pages show.

    async def rows(self, visitor: Visitor) -> list[Row]:
        role = await self.agents.roles.of(visitor.person)
        models, runs = await self.tuning.models(), await self._runs(visitor)
        default = self.settings.model
        rows = [
            Row(
                name=ITSELF,
                does="Talks with people, picks the right agent and manages the others",
                owner="Admins",
                starts="A message in Slack",
                model=models.get(None, default),
                runs=runs.get(None, (0, 0))[0],
                failed=runs.get(None, (0, 0))[1],
            )
        ]
        for agent in await self.agents.all():
            if agent.is_shown_to(visitor.person):
                count = runs.get(agent.id, (0, 0))
                rows.append(self._row(agent, visitor, role, models.get(agent.id, default), count))
        return rows

    def _row(
        self, agent: CustomAgent, visitor: Visitor, role: str, model: str, count: tuple[int, int]
    ) -> Row:
        trouble = agent.trouble or ""
        if agent.waits_for:
            trouble = f"{agent.waits_for} has to agree before it runs by itself"
        return Row(
            name=agent.name,
            does=_does(agent),
            owner=agent.owner,
            starts=_starts(agent),
            model=model,
            runs=count[0],
            failed=count[1],
            agent=agent,
            can_change=_can_change(agent, visitor.person, role),
            trouble=trouble,
        )

    async def _runs(self, visitor: Visitor) -> dict[UUID | None, tuple[int, int]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(_RUNS, (visitor.is_admin, visitor.person))
            return {row["agent_id"]: (row["runs"], row["failed"]) for row in await cur.fetchall()}

    async def can_add(self, visitor: Visitor) -> bool:
        return await self.agents.roles.of(visitor.person) != "member"

    async def changeable(self, visitor: Visitor) -> list[CustomAgent]:
        role = await self.agents.roles.of(visitor.person)
        return [one for one in await self.agents.all() if _can_change(one, visitor.person, role)]

    async def find(self, visitor: Visitor, name: str) -> CustomAgent:
        """Raises Refused, with the same words whether it is not there or not theirs to see."""
        agent = await self.agents.named(name)
        if agent is None or not agent.is_shown_to(visitor.person):
            raise Refused("There is no agent with that name.")
        return agent

    async def page(
        self, visitor: Visitor, agent: CustomAgent, form: Mapping[str, list[str]] | None = None
    ) -> Page:
        """form: what someone filled in and did not save, to go on with."""
        role = await self.agents.roles.of(visitor.person)
        models, runs = await self.tuning.models(), await self._runs(visitor)
        default = self.settings.model
        model = models.get(agent.id, default)
        row = self._row(agent, visitor, role, model, runs.get(agent.id, (0, 0)))
        args = to_save(agent, visitor.person)
        days, time = _split(agent.cron)
        on = {SCHEDULE: agent.cron, PULLS: agent.watches, INBOX: agent.watches_inbox}
        triggers = [name for name, is_on in on.items() if is_on]
        repositories = "\n".join(agent.watches)
        runs_as = agent.runner if agent.cron or agent.watches else visitor.person
        channel = agent.channel or ""
        timezone = agent.timezone if agent.cron else visitor.timezone.key
        if form is not None:
            args |= {name: form.get(name, []) for name in ("tools", "skills")}
            args["instructions"] = _one(form, "instructions")
            args["without_notes"] = _one(form, "notes", _notes(args)) == "no"
            triggers = form.get("triggers", triggers)
            days, time = _one(form, "days", days), _one(form, "time", time)
            timezone = _one(form, "timezone", timezone)
            repositories = _one(form, "repositories", repositories)
            runs_as = _one(form, "runs_as", runs_as)
            channel = _one(form, "channel", channel)
        # Only an admin gives tools to an agent that strangers start.
        only = {*agent.tools} if agent.reads_strangers and role != "admin" else None
        usable: list[str] = []
        if role == "admin":
            usable = await self.usable(model)
        return Page(
            row=row,
            args=args,
            tools=await self.tools(args["tools"], only),
            skills=await self.skills_to_pick(args["skills"]),
            triggers=triggers,
            days=days,
            time=time,
            timezone=timezone,
            repositories=repositories,
            runs_as=runs_as,
            channel=channel,
            places=await self._places(visitor, agent),
            versions=await self._versions(agent),
            knows=await self._knows(agent, visitor.person),
            keeps_knowledge=self.changes is not None,
            models=usable,
            default_model=default,
            own_model=models.get(agent.id, ""),
            about_models=self.about_models(usable) if usable else {},
            warning=warning(args, visitor.person).strip(),
        )

    def about_models(self, usable: list[str]) -> dict[str, str]:
        return {one: self.model_admin.about("", one) for one in {*usable, self.settings.model}}

    async def usable(self, model: str) -> list[str]:
        """The models to choose from, with the one that counts now."""
        # The first time, this loads what each provider needs.
        return list(dict.fromkeys([*await asyncio.to_thread(self.models.usable), model]))

    async def places(self, person: str) -> list[Place]:
        """Where this person wrote to loop in Slack, the last one first. They are in those channels,
        so an answer there tells them nothing that they could not read."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select c.channel, n.name, max(r.created_at) as at from runs r "
                "join slack_conversations c on c.thread_id = r.thread_id "
                "left join slack_channels n on n.channel = c.channel "
                # Not what an agent posted for them, as that can be in a channel of someone else.
                "where r.requested_by = %s and r.idempotency_key like 'slack:%%' "
                "group by c.channel, n.name order by at desc",
                (person,),
            )
            rows = await cur.fetchall()
        own = [Place(row["channel"], DIRECT) for row in rows if row["channel"].startswith("D")]
        shared = [
            Place(row["channel"], _channel(row["channel"], row["name"]))
            for row in rows
            if not row["channel"].startswith("D")
        ]
        return own[:1] + shared

    async def _places(self, visitor: Visitor, agent: CustomAgent) -> list[Place]:
        """With the one that it has now, which may be somebody else's."""
        there = await self.places(visitor.person)
        if not agent.channel or agent.channel in {one.channel for one in there}:
            return there
        return [Place(agent.channel, await self._where(agent)), *there]

    async def _where(self, agent: CustomAgent) -> str:
        if not agent.channel:
            return ""
        if agent.channel.startswith("D"):
            return "The direct messages in which it was set up"
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select name from slack_channels where channel = %s", (agent.channel,)
            )
            row = await cur.fetchone()
        return _channel(agent.channel, row and row["name"])

    async def tools(self, on: list[str], only: set[str] | None) -> list[Choice]:
        """All that there are: GitHub, those that loop brings, and those of other systems. Each set
        comes before its single tools."""
        connected, own = await self._connected(on), []
        for name, tools in (await self.agents.toolbox.all()).items():
            one = SETS[name]
            about, usable = one.about, [tool for tool in tools if tool.mode != OFF]
            if one.needs and not getattr(self.settings, one.needs):
                about = f"{about}. Not set up on this server"
            own.append(
                Choice(
                    *(name, one.title, about, _rule([tool.mode for tool in usable], one)),
                    *(name in on, one.group),
                )
            )
            for tool in usable if len(tools) > 1 else ():
                key = f"{name}:{tool.name}"
                rule = MODES[tool.mode].capitalize()
                own.append(Choice(key, tool.title, _first(tool.about), rule, key in on, one.group))
        found = [*connected.pop("github", ()), *own]
        found += [choice for choices in connected.values() for choice in choices]
        there = {one.name for one in found}
        gone = [
            Choice(one, one, "Switched off, or no longer there", "", True, "Not usable now")
            for one in on
            if one not in there
        ]
        return [one for one in [*found, *gone] if only is None or one.name in only]

    async def _connected(self, on: list[str]) -> dict[str, list[Choice]]:
        """Those of connections, by its name."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select c.name, c.url, c.sign_in, t.name as tool, t.mode, "
                "t.tool->>'description' as about from connections c "
                "left join connection_tools t on t.connection_id = c.id "
                "where c.removed_at is null order by c.name, t.name"
            )
            rows = await cur.fetchall()
        tools: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            tools.setdefault(row["name"], []).append(row)
        found = {}
        for name, some in tools.items():
            title, some_on = title_of(name), [row for row in some if row["tool"]]
            rule = _rule([row["mode"] for row in some_on])
            about = GITHUB_ABOUT if some[0]["sign_in"] == GITHUB else some[0]["url"]
            whole = Choice(name, f"All of {title}", about, rule, name in on, title)
            found[name] = [whole]
            for row in some_on:
                key, rule = f"{name}:{row['tool']}", MODES[row["mode"]].capitalize()
                about = _first(row["about"] or "")
                found[name].append(Choice(key, label(row["tool"]), about, rule, key in on, title))
        return found

    async def skills_to_pick(self, on: list[str]) -> list[Choice]:
        skills = await self.agents.skills.current() if self.agents.skills else None
        found = []
        for name in skills.names() if skills else []:
            problem = skills.problem(name)
            about = f"Cannot be used: {problem}" if problem else skills.load(name).description
            found.append(Choice(name, name, about, "", name in on))
        there = {one.name for one in found}
        return found + [
            Choice(one, one, "No longer there", "", True) for one in on if one not in there
        ]

    async def _versions(self, agent: CustomAgent) -> list[Version]:
        """The newest first, each with what it changed."""
        found, before = [], None
        for number, (one, at) in enumerate(await self.agents.versions(agent), 1):
            changes = differences(before, one) if before else []
            what = ", ".join(change.what for change in changes)
            words = f"Changed: {what.lower()}" if what else "Saved again" if before else "Made"
            found.append(Version(number, words, one.saved_by, at, changes))
            before = one
        return found[::-1]

    async def _knows(self, agent: CustomAgent, person: str) -> list[Entry] | None:
        if self.changes is None:
            return None
        try:
            return await self.changes.knowledge.entries(agent.id, person)
        except Unavailable as error:
            log.warning("could not load what %s knows: %s", agent.name, error)
            return None

    # What people change. All of it raises Refused.

    async def add(self, visitor: Visitor, name: str, instructions: str) -> CustomAgent:
        args = {"name": name, "instructions": instructions, "timezone": visitor.timezone.key}
        if await self.agents.named(name):
            # Saving would replace that one.
            raise Refused("That name is taken. Choose another one.")
        return await self.agents.save(Person(visitor.person), args)

    def filled_in(
        self, visitor: Visitor, agent: CustomAgent, form: Mapping[str, list[str]]
    ) -> dict[str, Any]:
        """What to save for the agent to be as in the form. With "part", the form has only that
        part of it."""
        args, part = to_save(agent, visitor.person), _one(form, "part")
        if part in ("", "instructions"):
            args["instructions"] = _one(form, "instructions")
        for one in ("tools", "skills"):
            # A form cannot tell none from not there.
            if part in ("", one):
                args[one] = form.get(one, [])
        if part == "starts" or not part and "triggers" in form:
            args |= _triggers(agent, form)
        args["without_notes"] = _one(form, "notes", _notes(args)) == "no"
        if not (args["cron"] or args["watch_repositories"]):
            args.pop("runs_as", None)
        elif "runs_as" in form:
            given = _one(form, "runs_as").strip()
            runner = as_person(given) if given else visitor.person
            if runner is None:
                raise Refused("Give the email address of the person whom it runs as.")
            args["runs_as"] = None if runner == visitor.person else runner
        return args

    async def _by(
        self, visitor: Visitor, agent: CustomAgent, form: Mapping[str, list[str]]
    ) -> Person:
        """Who saves it, with the channel that they chose if it is another one."""
        channel = _one(form, "channel")
        needs_one = {SCHEDULE, PULLS} & set(form.get("triggers", []))
        if not channel or channel == agent.channel or not needs_one:
            return Person(visitor.person)
        if channel not in {one.channel for one in await self.places(visitor.person)}:
            raise Refused("Choose a channel in which you wrote to loop before.")
        return Person(visitor.person, channel)

    async def review_setup(
        self, visitor: Visitor, agent: CustomAgent, form: Mapping[str, list[str]]
    ) -> Review:
        self._check_seen(agent, form)
        args, by = self.filled_in(visitor, agent, form), await self._by(visitor, agent, form)
        if problem := await self.agents.refusal(by, "save_agent", args):
            raise Refused(problem)
        changes = differences(agent, args, visitor.person)
        if by.channel:
            names = {one.channel: one.label for one in await self.places(visitor.person)}
            now = await self._where(agent) or "Nowhere"
            changes.append(Change("Answers go to", now, names[by.channel]))
        if not changes:
            raise Refused("Nothing is different from what is saved.")
        number = len(await self.agents.versions(agent)) + 1
        notes = [warning(args, visitor.person).strip()]
        if runner := args.get("runs_as"):
            notes.append(f"{runner} has to agree before it runs by itself.")
        if args["watch_inbox"] and not agent.watches_inbox:
            notes.append(
                "From then on only you see it, nothing but your email starts it, and it stays that "
                "way. For anything else you make another agent."
            )
        count = "1 change" if len(changes) == 1 else f"{len(changes)} changes"
        return Review(
            f"{count} to {agent.name}, not saved yet",
            f"Save as version {number}",
            changes,
            "\n\n".join(filter(None, notes)),
        )

    async def save_setup(
        self, visitor: Visitor, agent: CustomAgent, form: Mapping[str, list[str]]
    ) -> None:
        self._check_seen(agent, form)
        args, by = self.filled_in(visitor, agent, form), await self._by(visitor, agent, form)
        visit = _uuid(_one(form, "auto"))
        if visit and not by.channel and not differences(agent, args, visitor.person):
            return
        await self.agents.save(by, args, keeps_channel=by.channel is None, visit=visit)

    async def rename(self, visitor: Visitor, agent: CustomAgent, name: str) -> str:
        args = {"name": agent.name, "new_name": name.strip().lower()}
        await self.manage.change(Person(visitor.person), args, str(agent.version))
        return args["new_name"]

    async def review_owner(self, visitor: Visitor, agent: CustomAgent, owner: str) -> Review:
        by, args = Person(visitor.person), {"name": agent.name, "new_owner": owner}
        if problem := await self.manage.refusal(by, args):
            raise Refused(problem)
        shown = await self.manage.preview(by, args)
        return Review(f"Hand {agent.name} over", "Hand it over", text=shown["text"])

    async def set_owner(self, visitor: Visitor, agent: CustomAgent, owner: str, seen: str) -> None:
        self._check_seen(agent, {"version": [seen]})
        args = {"name": agent.name, "new_owner": owner}
        await self.manage.change(Person(visitor.person), args, seen)

    async def review_agree(self, visitor: Visitor, agent: CustomAgent, agree: bool) -> Review:
        by, args = Person(visitor.person), {"name": agent.name, "agree": agree}
        if problem := await self.agents.refusal(by, "run_agent_as_me", args):
            raise Refused(problem.replace("run as them", "run as you"))
        shown = await self.agents.preview(by, "run_agent_as_me", args)
        title = f"Let {agent.name} run as you" if agree else f"Stop {agent.name} running as you"
        return Review(title, "Let it" if agree else "Stop it", text=shown["text"])

    async def agree(self, visitor: Visitor, agent: CustomAgent, agree: bool, seen: str) -> None:
        self._check_seen(agent, {"version": [seen]})
        await self.agents.agree(Person(visitor.person), agent.name, agree, seen)

    async def pause(self, visitor: Visitor, agent: CustomAgent, pause: bool) -> None:
        args = {"name": agent.name, "pause": pause}
        await self.manage.change(Person(visitor.person), args, str(agent.version))

    async def set_look(self, visitor: Visitor, agent: CustomAgent, icon: str, color: str) -> None:
        """What it looks like changes nothing that it does, so there is nothing to look at first."""
        if icon not in ICONS or color not in COLORS:
            raise Refused("Choose an icon and a color from the list.")
        # As in manage.py: whoever has an inbox connected needs no role for its agent, and nobody
        # else finds that one.
        if not agent.watches_inbox:
            role = await self.agents.roles.of(visitor.person)
            await self.agents.check_role(visitor.person, role, agent)
        async with self.pool.connection() as conn:
            await set_look(conn, agent.id, icon, color)

    async def review_restore(self, visitor: Visitor, agent: CustomAgent, number: int) -> Review:
        by, args = Person(visitor.person), {"name": agent.name, "version": number}
        if problem := await self.manage.refusal(by, args):
            raise Refused(problem)
        versions = await self.agents.versions(agent)
        new = await self.as_in(visitor, agent, number)
        notes = [warning(new, visitor.person).strip()]
        if runner := new.get("runs_as"):
            notes.append(f"{runner} has to agree before it runs by itself.")
        return Review(
            f"Take {agent.name} back to version {number}",
            f"Save as version {len(versions) + 1}",
            differences(agent, new, visitor.person),
            "\n\n".join(filter(None, notes)),
        )

    async def as_in(self, visitor: Visitor, agent: CustomAgent, number: int) -> dict[str, Any]:
        """What to save for the agent to be as it was in this version, which has to be there."""
        old, _ = (await self.agents.versions(agent))[number - 1]
        return to_save(old, visitor.person)

    async def restore(self, visitor: Visitor, agent: CustomAgent, number: int, seen: str) -> None:
        self._check_seen(agent, {"version": [seen]})
        args = {"name": agent.name, "version": number}
        await self.manage.change(Person(visitor.person), args, seen)

    async def review_remove(self, visitor: Visitor, agent: CustomAgent) -> Review:
        by, args = Person(visitor.person), {"name": agent.name}
        if problem := await self.agents.refusal(by, "remove_agent", args):
            raise Refused(problem)
        text = (
            "New email then starts nothing any more."
            if agent.watches_inbox
            else "It will be gone for everyone, and cannot be brought back here."
        )
        return Review(f"Remove {agent.name}", "Remove it", text=text)

    async def remove(self, visitor: Visitor, agent: CustomAgent) -> None:
        await self.agents.remove(Person(visitor.person), agent.name)

    async def review_model(
        self, visitor: Visitor, agent: CustomAgent, model: str
    ) -> tuple[Review, str]:
        """With what the model is now, to notice if somebody changes that meanwhile."""
        by, args = Person(visitor.person), {"agent": agent.name, "model": model or None}
        if problem := await self.model_admin.refusal(by, "choose_model", args):
            raise Refused(problem)
        shown = await self.model_admin.preview(by, "choose_model", args)
        return Review("Change the model", "Change it", text=shown["text"]), shown["version"]

    async def set_model(self, visitor: Visitor, agent: CustomAgent, model: str, seen: str) -> None:
        args = {"agent": agent.name, "model": model or None}
        try:
            await self.model_admin.change(Person(visitor.person), "choose_model", args, seen)
        except Refused as error:
            raise Refused(str(error).replace("they were asked", "you were asked")) from None

    async def teach(self, visitor: Visitor, agent: CustomAgent, text: str) -> None:
        changes, text = self._knowledge(), one_line(text)
        await self._may_teach(changes, visitor, agent, "add_knowledge", text)
        await self._loom(changes.knowledge.add(agent.id, visitor.person, str(uuid4()), text))

    async def unteach(self, visitor: Visitor, agent: CustomAgent, text: str) -> None:
        changes = self._knowledge()
        there = await self._may_teach(changes, visitor, agent, "remove_knowledge", text)
        for entry in there:
            await self._loom(changes.knowledge.remove(agent.id, visitor.person, entry.id))

    async def _may_teach(
        self, changes: Changes, visitor: Visitor, agent: CustomAgent, how: str, text: str
    ) -> list[Entry]:
        try:
            return await changes.check(agent, visitor.person, how, {"text": text})
        except Refused as error:
            # Those words are for the agent.
            said = str(error).replace("You know", "It knows").replace("You do not", "It does not")
            raise Refused(said) from None

    def _knowledge(self) -> Changes:
        if self.changes is None:
            raise Refused("Agents cannot keep knowledge on this server.")
        return self.changes

    async def _loom(self, call: Any) -> None:
        try:
            await call
        except Unavailable as error:
            raise Refused(f"That may not have been saved. Loom said: {error}") from None

    def _check_seen(self, agent: CustomAgent, form: Mapping[str, list[str]]) -> None:
        if _one(form, "version") != str(agent.version):
            raise Refused(CHANGED_MEANWHILE)


def differences(
    old: CustomAgent, new: CustomAgent | dict[str, Any], person: str = ""
) -> list[Change]:
    """How an agent changes. person: who saves it, if new is what they would save."""
    if isinstance(new, CustomAgent):
        new_runner = new.runner
        new = to_save(new, "")
    else:
        new_runner = new.get("runs_as") or person
    changes = []
    if lines := changed_lines(old.instructions, new["instructions"]):
        changes.append(Change("Instructions", lines=lines))
    pairs = [
        ("Tools", _titles(old.tools), _titles(new["tools"])),
        ("Skills", ", ".join(sorted(old.skills)), ", ".join(sorted(new["skills"]))),
        (
            "Schedule",
            schedule(old.cron, old.timezone) if old.cron else "",
            schedule(new["cron"], new["timezone"]) if new["cron"] else "",
        ),
        (
            "New email",
            "Starts it" if old.watches_inbox else "",
            "Starts it" if new["watch_inbox"] else "",
        ),
        ("Pull requests", ", ".join(old.watches), ", ".join(new["watch_repositories"])),
        (
            "Sees the notes about a person",
            "No" if old.without_notes else "Yes",
            "No" if new.get("without_notes") else "Yes",
        ),
    ]
    # An agent that somebody else saves would else use their access without a word about it.
    if old.cron or old.watches or new["cron"] or new["watch_repositories"]:
        now = old.runner if old.cron or old.watches else ""
        then = new_runner if new["cron"] or new["watch_repositories"] else ""
        pairs.append(("Runs as", now, then))
    changes += [
        Change(what, now or "None", then or "None") for what, now, then in pairs if now != then
    ]
    return changes


def _loom(settings: Settings) -> Loom | None:
    try:
        return make_loom(settings)
    except ValueError as error:
        # The worker does not start then. The pages can do without.
        log.warning("%s", error)
        return None


def _uuid(text: str) -> UUID | None:
    try:
        return UUID(text)
    except ValueError:
        return None


def _notes(args: Mapping[str, Any]) -> str:
    return "no" if args.get("without_notes") else "yes"


def _titles(tools: list[str]) -> str:
    return ", ".join(sorted(map(tool_title, tools)))


def tool_title(name: str) -> str:
    """What people read for something that an agent was given."""
    whole, _, one = name.partition(":")
    title = SETS[whole].title if whole in SETS else title_of(whole)
    return f"{title}: {label(one)}" if one else title


def _rule(modes: list[str], own: ToolSet | None = None) -> str:
    """How the tools of a set may be used, if that is the same for all."""
    if own and not own.tools and not modes:
        # Nothing is known about single tools, as Loom is not set up here.
        modes = ["ask" if own.is_fixed else own.usual]
    if not modes:
        return "All off"
    return MODES[modes[0]].capitalize() if len(set(modes)) == 1 else "Depends on the tool"


def _first(text: str) -> str:
    """Enough of a description to choose by."""
    line = " ".join(text.split())
    return line if len(line) <= 120 else f"{line[:119].rstrip()}…"


def _triggers(agent: CustomAgent, form: Mapping[str, list[str]]) -> dict[str, Any]:
    """What starts the agent, as in the form. Whether these fit together is for the agents to say.
    Raises Refused."""
    on = set(form.get("triggers", []))
    if on - {SCHEDULE, PULLS, INBOX}:
        raise Refused("Choose what starts it from the list.")
    args = {"cron": None, "timezone": "UTC", "watch_repositories": [], "watch_inbox": INBOX in on}
    if PULLS in on:
        names = re.split(r"[\s,]+", _one(form, "repositories"))
        args["watch_repositories"] = [name for name in names if name]
        if not args["watch_repositories"]:
            raise Refused("Say which repositories, each as owner/name.")
    if SCHEDULE not in on:
        return args
    days = _one(form, "days")
    if days == AS_IT_IS and agent.cron:
        return {**args, "cron": agent.cron, "timezone": agent.timezone}
    time = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", _one(form, "time"))
    if days not in DAYS or not time:
        raise Refused("Give the time as hours and minutes, such as 09:00.")
    cron = f"{int(time[2])} {int(time[1])} * * {days}"
    return {**args, "cron": cron, "timezone": _one(form, "timezone").strip()}


def schedule(cron: str, timezone: str) -> str:
    days, time = _split(cron)
    return f"{cron} ({timezone})" if days == AS_IT_IS else f"{DAYS[days]} at {time} ({timezone})"


def _split(cron: str | None) -> tuple[str, str]:
    """The days and the time that the form has for it."""
    if not cron:
        return "1-5", "09:00"
    found = re.fullmatch(r"(\d{1,2}) (\d{1,2}) \* \* (\S+)", cron)
    if not found or found[3] not in DAYS:
        return AS_IT_IS, "09:00"
    return found[3], f"{int(found[2]):02}:{int(found[1]):02}"


def _can_change(agent: CustomAgent, person: str, role: str) -> bool:
    """Only for what to show. Each change is checked again when it is made."""
    if agent.watches_inbox:
        return agent.owner == person
    return role == "admin" or role == "builder" and agent.owner == person


def _channel(channel: str, name: str | None) -> str:
    return f"#{name}" if name else f"Channel {channel}"


def _does(agent: CustomAgent) -> str:
    first = next((line.strip() for line in agent.instructions.splitlines() if line.strip()), "")
    return first if len(first) <= 140 else f"{first[:139].rstrip()}…"


def _starts(agent: CustomAgent) -> str:
    if agent.watches_inbox:
        return "A new email"
    found = [schedule(agent.cron, agent.timezone)] if agent.cron else []
    if agent.watches:
        found.append(f"{'a' if found else 'A'} new pull request in {', '.join(agent.watches)}")
    return ", and ".join(found) or "Only when asked"


def _one(form: Mapping[str, list[str]], name: str, otherwise: str = "") -> str:
    return form[name][0] if form.get(name) else otherwise
