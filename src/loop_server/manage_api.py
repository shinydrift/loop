"""The part of the HTTP API that changes how loop is set up: agents, skills, people, settings and
connections to other systems.

It goes by the same rules as the web application, for the person whose key it is. A change is made
at once, as whoever sends it knows what is in it. Signing in at other systems stays in the browser.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from loop_server.asking import can_be_asked
from loop_server.custom import CustomAgent, Person, Refused
from loop_server.desk import Desk, differences
from loop_server.forms import BadForm, body_of
from loop_server.manage import to_save
from loop_server.office import Link, Office, PluginRow, SkillRow
from loop_server.office_pages import download, to_you
from loop_server.roles import Role
from loop_server.skills import MAX_BYTES, BadSkill, package, unzip
from loop_server.traces import ITSELF
from loop_server.visits import Visitor

type Mode = Literal["ask", "at_once", "always", "off"]
Text = Annotated[str, Field(max_length=100_000)]


class Sent(BaseModel):
    # So that a field with a typing error is not left out without a word.
    model_config = ConfigDict(extra="forbid")


class Setup(Sent):
    """What an agent is made of. In a change, what is left out stays as it is."""

    instructions: Text = ""
    tools: list[str] = []
    skills: list[str] = []
    cron: str | None = None
    timezone: str = "UTC"
    watch_repositories: list[str] = []
    watch_inbox: bool = False
    # None for whoever saves it.
    runs_as: str | None = None
    # True to keep the notes about the person from it.
    without_notes: bool = False
    # Where answers go that nobody asked for just then. One of GET /channels.
    channel: str | None = None


class NewAgent(Setup):
    name: str


class AgentChange(Setup):
    # The one that this change is based on, to have it refused if someone else was faster.
    version: UUID | None = None


class SkillChange(Sent):
    description: Text
    text: Text


class Itself(Sent):
    """What loop itself does for everyone. What is left out stays as it is."""

    wishes: Text | None = None
    skills: list[str] | None = None


class LimitChange(Sent):
    """In US dollars. What is left out stays as it is."""

    run: float | None = None
    day: float | None = None
    person: float | None = None
    strangers: float | None = None


class NewConnection(Sent):
    name: str
    url: str
    links_to: str | None = None


class Answers(Sent):
    """To the questions of a plugin, by their key."""

    answers: dict[str, str] = {}


class VersionView(BaseModel):
    number: int
    what: str
    saved_by: str
    saved_at: datetime


class KnownView(BaseModel):
    id: str
    text: str
    added_by: str
    added_at: datetime


class AgentSetup(BaseModel):
    name: str
    owner: str
    version: UUID
    instructions: str
    tools: list[str]
    skills: list[str]
    cron: str | None
    timezone: str
    watch_repositories: list[str]
    watch_inbox: bool
    starts_by: str | None
    # Whom it runs as by itself, and who still has to agree to that.
    runs_as: str | None
    waits_for: str | None
    without_notes: bool
    channel: str | None
    next_at: datetime | None
    trouble: str
    paused: bool
    takes_messages: bool
    can_change: bool
    model: str
    versions: list[VersionView]
    # None if they are not kept on this server, or could not be loaded.
    knows: list[KnownView] | None


class ChannelView(BaseModel):
    channel: str
    label: str


class SkillView(BaseModel):
    name: str
    description: str
    problem: str
    agents: list[str]
    saved_by: str
    saved_at: datetime | None
    text: str
    license: str
    compatibility: str
    metadata: dict[str, str]
    # The tools that its author wants to run without a question. loop goes by its own rules.
    allowed_tools: list[str]
    # The size of each other file, by its path.
    files: dict[str, int]


class PersonView(BaseModel):
    person: str
    role: Role
    given_by: str
    last_at: datetime | None


class LimitView(BaseModel):
    name: str
    what: str
    now: str
    default: str


class SettingsView(BaseModel):
    wishes: str
    skills: list[str]
    model: str
    default_model: str
    # Those to choose from. Only admins see them.
    models: list[str]
    limits: list[LimitView]


class ToolView(BaseModel):
    name: str
    about: str
    mode: Mode
    only_reads: bool
    has_changed: bool


class ConnectionView(BaseModel):
    """A connection to another system, or tools that loop brings, with "built_in" as sign_in."""

    name: str
    title: str
    # The system that it is listed under.
    group: str
    about: str
    # Whether this server has what they need, such as a Loom.
    is_ready: bool
    url: str
    links_to: str | None
    sign_in: str
    added_by: str
    agents: list[str]
    tools: list[ToolView]
    problem: str


class PluginView(BaseModel):
    name: str
    title: str
    version: str
    about: str
    # Who uploaded it. Empty for one that comes with loop.
    added_by: str
    installed_by: str
    installed_at: datetime | None
    # Whether there is another version than the one that is installed.
    is_newer: bool
    # What is left to do for whoever asks.
    steps: list[str]
    questions: dict[str, str]
    # All that it adds.
    adds: str


def manage_router(
    desk: Desk,
    office: Office,
    reading: Callable[..., Awaitable[Visitor]],
    changing: Callable[..., Awaitable[Visitor]],
) -> APIRouter:
    """reading, changing: who sends a request, if their key is good for that."""
    router = APIRouter()
    agents = desk.agents

    async def as_admin(visitor: Annotated[Visitor, Depends(changing)]) -> Visitor:
        if not visitor.is_admin:
            raise HTTPException(403, "Only an admin can do this")
        return visitor

    Reader = Annotated[Visitor, Depends(reading)]
    Changer = Annotated[Visitor, Depends(changing)]
    Admin = Annotated[Visitor, Depends(as_admin)]

    async def change(visitor: Visitor, name: str, args: dict[str, Any]) -> None:
        _, seen = await office.review(visitor, name, args)
        await office.make(visitor, name, args, seen)

    async def find(visitor: Visitor, name: str) -> CustomAgent:
        try:
            return await desk.find(visitor, name)
        except Refused:
            raise HTTPException(404, "No such agent") from None

    async def shown(visitor: Visitor, name: str) -> AgentSetup:
        agent = await find(visitor, name)
        page = await desk.page(visitor, agent)
        by_itself = bool(agent.cron or agent.watches)
        return AgentSetup(
            name=agent.name,
            owner=agent.owner,
            version=agent.version,
            instructions=agent.instructions,
            tools=agent.tools,
            skills=agent.skills,
            cron=agent.cron,
            timezone=agent.timezone,
            watch_repositories=agent.watches,
            watch_inbox=agent.watches_inbox,
            starts_by=agent.starts_by(),
            runs_as=agent.runner if by_itself else None,
            waits_for=agent.waits_for,
            without_notes=agent.without_notes,
            channel=agent.channel,
            next_at=agent.next_at,
            trouble=page.row.trouble,
            paused=agent.paused,
            takes_messages=can_be_asked(agent),
            can_change=page.row.can_change,
            model=page.row.model,
            versions=[
                VersionView(number=v.number, what=v.what, saved_by=v.saved_by, saved_at=v.at)
                for v in page.versions
            ],
            knows=None
            if page.knows is None
            else [
                KnownView(id=e.id, text=e.text, added_by=e.added_by, added_at=e.added_at)
                for e in page.knows
            ],
        )

    async def by(visitor: Visitor, channel: str | None) -> Person:
        """Who saves an agent, with the channel that they chose."""
        if channel and channel not in {one.channel for one in await desk.places(visitor.person)}:
            raise Refused("Choose a channel in which you wrote to loop before.")
        return Person(visitor.person, channel)

    # Agents. The list is in api.py, as every key can read it.

    @router.get("/channels")
    async def list_channels(visitor: Reader) -> list[ChannelView]:
        """Where this person can have the answers of an agent that runs by itself."""
        found = await desk.places(visitor.person)
        return [ChannelView(channel=one.channel, label=one.label) for one in found]

    @router.get("/agents/{name}")
    async def read_agent(visitor: Reader, name: str) -> AgentSetup:
        return await shown(visitor, name)

    @router.post("/agents", status_code=201)
    async def add_agent(visitor: Changer, body: NewAgent) -> AgentSetup:
        if await agents.named(body.name):
            # Saving would replace that one.
            raise Refused("That name is taken. Choose another one.")
        args = body.model_dump(exclude={"channel"})
        made = await agents.save(await by(visitor, body.channel), args)
        return await shown(visitor, made.name)

    @router.patch("/agents/{name}")
    async def change_agent(visitor: Changer, name: str, body: AgentChange) -> AgentSetup:
        agent = await find(visitor, name)
        if body.version and body.version != agent.version:
            raise HTTPException(409, "Someone changed this agent since that version")
        given = body.model_dump(exclude_unset=True, exclude={"version", "channel"})
        args = {**to_save(agent, visitor.person), **given}
        if not (args["cron"] or args["watch_repositories"]) and "runs_as" not in given:
            args.pop("runs_as", None)  # It no longer runs by itself.
        saver = await by(visitor, body.channel if body.channel != agent.channel else None)
        if saver.channel or differences(agent, args, visitor.person):
            await agents.save(saver, args, keeps_channel=saver.channel is None)
        return await shown(visitor, name)

    @router.delete("/agents/{name}", status_code=204)
    async def remove_agent(visitor: Changer, name: str) -> None:
        await desk.remove(visitor, await find(visitor, name))

    @router.put("/agents/{name}/name")
    async def rename_agent(
        visitor: Changer, name: str, to: Annotated[str, Body(embed=True, alias="name")]
    ) -> AgentSetup:
        return await shown(visitor, await desk.rename(visitor, await find(visitor, name), to))

    @router.put("/agents/{name}/owner")
    async def hand_over_agent(
        visitor: Changer, name: str, owner: Annotated[str, Body(embed=True)]
    ) -> AgentSetup:
        agent = await find(visitor, name)
        await desk.set_owner(visitor, agent, owner, str(agent.version))
        return await shown(visitor, name)

    @router.put("/agents/{name}/paused")
    async def pause_agent(
        visitor: Changer, name: str, paused: Annotated[bool, Body(embed=True)]
    ) -> AgentSetup:
        agent = await find(visitor, name)
        if agent.paused != paused:
            await desk.pause(visitor, agent, paused)
        return await shown(visitor, name)

    @router.put("/agents/{name}/model")
    async def choose_model(
        visitor: Admin, name: str, model: Annotated[str | None, Body(embed=True)]
    ) -> AgentSetup:
        """null for the one in the server's settings."""
        agent = await find(visitor, name)
        _, seen = await desk.review_model(visitor, agent, model or "")
        await desk.set_model(visitor, agent, model or "", seen)
        return await shown(visitor, name)

    @router.post("/agents/{name}/restore")
    async def restore_agent(
        visitor: Changer, name: str, number: Annotated[int, Body(embed=True)]
    ) -> AgentSetup:
        """Take it back to an earlier version, by its number."""
        agent = await find(visitor, name)
        await desk.restore(visitor, agent, number, str(agent.version))
        return await shown(visitor, name)

    @router.post("/agents/{name}/agree")
    async def agree(
        visitor: Changer,
        name: str,
        agree: Annotated[bool, Body(embed=True)],
        version: Annotated[UUID, Body(embed=True)],
    ) -> AgentSetup:
        """Let an agent run as you, or stop that. version: the one that you looked at."""
        await desk.agree(visitor, await find(visitor, name), agree, str(version))
        return await shown(visitor, name)

    @router.post("/agents/{name}/knowledge", status_code=201)
    async def teach_agent(
        visitor: Changer, name: str, text: Annotated[Text, Body(embed=True)]
    ) -> AgentSetup:
        await desk.teach(visitor, await find(visitor, name), text)
        return await shown(visitor, name)

    @router.delete("/agents/{name}/knowledge/{id}", status_code=204)
    async def unteach_agent(visitor: Changer, name: str, id: str) -> None:
        agent = await find(visitor, name)
        knows = (await desk.page(visitor, agent)).knows or []
        entry = next((one for one in knows if one.id == id), None)
        if entry is None:
            raise HTTPException(404, "No such entry")
        await desk.unteach(visitor, agent, entry.text)

    # Skills

    async def shown_skill(visitor: Visitor, name: str) -> SkillView:
        if (row := await office.skill(visitor, name)) is None:
            raise HTTPException(404, "No such skill")
        return _skill(row)

    @router.get("/skills")
    async def list_skills(visitor: Reader) -> list[SkillView]:
        return [_skill(row) for row in await office.skills(visitor)]

    @router.get("/skills/{name}")
    async def read_skill(visitor: Reader, name: str) -> SkillView:
        return await shown_skill(visitor, name)

    @router.put("/skills/{name}")
    async def save_skill(visitor: Admin, name: str, body: SkillChange) -> SkillView:
        """Add it, or replace the one that has this name."""
        await change(visitor, "save_skill", {"name": name, **body.model_dump()})
        return await shown_skill(visitor, name)

    @router.delete("/skills/{name}", status_code=204)
    async def remove_skill(visitor: Admin, name: str) -> None:
        await shown_skill(visitor, name)
        await change(visitor, "remove_skill", {"name": name})

    async def sent_file(request: Request) -> bytes:
        try:
            return bytes(await body_of(request, MAX_BYTES, "This file is too large."))
        except BadForm as error:
            raise HTTPException(error.status, str(error)) from None

    zipped = {"requestBody": {"content": {"application/zip": {}}, "required": True}}
    any_file = {"requestBody": {"content": {"application/octet-stream": {}}, "required": True}}

    @router.post("/skills", status_code=201, openapi_extra=zipped)
    async def upload_skill(visitor: Admin, request: Request, replace: bool = False) -> SkillView:
        """Add a whole skill: a zip file with a SKILL.md and all its other files. With replace, it
        takes the place of the one with the same name."""
        try:
            found = package(await asyncio.to_thread(unzip, await sent_file(request)))
        except BadSkill as error:
            raise Refused(str(error)) from None
        seen = await office.admin.seen(found.name) if replace else "none"
        await office.upload_skill(visitor, found, seen)
        return await shown_skill(visitor, found.name)

    @router.get("/skills/{name}/files/{path:path}")
    async def read_skill_file(visitor: Reader, name: str, path: str) -> Response:
        """What is in one of its files. SKILL.md has all but those."""
        if (data := await office.skill_file(name, path)) is None:
            raise HTTPException(404, "No such file")
        return download(data, path)

    @router.put("/skills/{name}/files/{path:path}", openapi_extra=any_file)
    async def save_skill_file(visitor: Admin, name: str, path: str, request: Request) -> SkillView:
        """Add a file, or replace the one at this path."""
        await shown_skill(visitor, name)
        await office.change_skill_files(visitor, name, {path: await sent_file(request)})
        return await shown_skill(visitor, name)

    @router.delete("/skills/{name}/files/{path:path}", status_code=204)
    async def remove_skill_file(visitor: Admin, name: str, path: str) -> None:
        await shown_skill(visitor, name)
        await office.change_skill_files(visitor, name, {path: None})

    # People

    @router.get("/people")
    async def list_people(visitor: Reader) -> list[PersonView]:
        return [PersonView(**vars(one)) for one in await office.people(visitor)]

    @router.put("/people/{person}")
    async def give_role(
        visitor: Admin, person: str, role: Annotated[Role, Body(embed=True)]
    ) -> list[PersonView]:
        await change(visitor, "set_role", {"person": person.strip().lower(), "role": role})
        return await list_people(visitor)

    # What counts for everyone

    @router.get("/settings")
    async def read_settings(visitor: Reader) -> SettingsView:
        house = await office.house(visitor)
        return SettingsView(
            wishes=house.itself.wishes,
            skills=list(house.itself.skills),
            model=house.model,
            default_model=house.default_model,
            models=house.models,
            limits=[LimitView(**vars(one)) for one in house.limits],
        )

    @router.patch("/settings/loop")
    async def change_loop(visitor: Admin, body: Itself) -> SettingsView:
        now = (await office.house(visitor)).itself
        wishes = now.wishes if body.wishes is None else body.wishes
        skills = list(now.skills) if body.skills is None else body.skills
        await change(visitor, "change_loop", {"wishes": wishes, "skills": skills})
        return await read_settings(visitor)

    @router.put("/settings/model")
    async def choose_own_model(
        visitor: Admin, model: Annotated[str | None, Body(embed=True)]
    ) -> SettingsView:
        """The model of loop itself. null for the one in the server's settings."""
        await change(visitor, "choose_model", {"agent": ITSELF, "model": model})
        return await read_settings(visitor)

    @router.patch("/settings/limits")
    async def change_limits(visitor: Admin, body: LimitChange) -> SettingsView:
        given = {name: str(one) for name, one in body.model_dump(exclude_none=True).items()}
        if not given:
            raise Refused("Give at least one limit.")
        await change(visitor, "change_limits", given)
        return await read_settings(visitor)

    @router.delete("/settings/limits")
    async def reset_limits(visitor: Admin) -> SettingsView:
        """Go back to the limits in the server's settings."""
        await change(visitor, "change_limits", {"reset": True})
        return await read_settings(visitor)

    # Connections

    async def shown_link(visitor: Visitor, name: str) -> Link:
        try:
            return await office.link(visitor, name)
        except Refused:
            raise HTTPException(404, "No such connection") from None

    @router.get("/connections")
    async def list_connections(visitor: Reader) -> list[ConnectionView]:
        return [_connection(one) for one in await office.links()]

    @router.get("/connections/{name}")
    async def read_connection(visitor: Reader, name: str) -> ConnectionView:
        """For an admin who is signed in there, with the tools that are off too."""
        return _connection(await shown_link(visitor, name))

    @router.post("/connections", status_code=201)
    async def add_connection(visitor: Admin, body: NewConnection) -> ConnectionView:
        await change(visitor, "add_connection", body.model_dump())
        return _connection(await shown_link(visitor, body.name))

    @router.delete("/connections/{name}", status_code=204)
    async def remove_connection(visitor: Admin, name: str) -> None:
        await shown_link(visitor, name)
        await change(visitor, "remove_connection", {"name": name})

    @router.patch("/connections/{name}/tools")
    async def switch_tools(
        visitor: Admin, name: str, tools: Annotated[dict[str, Mode], Body(embed=True)]
    ) -> ConnectionView:
        """How each of these tools may be used. The others stay as they are."""
        await shown_link(visitor, name)
        wanted: dict[str, list[str]] = {}
        for tool, mode in tools.items():
            wanted.setdefault(mode, []).append(tool)
        if not wanted:
            raise Refused("Name at least one tool.")
        await change(visitor, "switch_connection_tools", {"name": name, **wanted})
        return _connection(await shown_link(visitor, name))

    # Plugins

    async def shown_plugin(visitor: Visitor, name: str) -> PluginView:
        if (row := await office.plugin(visitor, name)) is None:
            raise HTTPException(404, "No such plugin")
        return _plugin(row)

    async def change_plugin(
        visitor: Visitor, change_name: str, name: str, **args: Any
    ) -> PluginView:
        await shown_plugin(visitor, name)
        await change(visitor, change_name, {"name": name, **args})
        return await shown_plugin(visitor, name)

    @router.get("/plugins")
    async def list_plugins(visitor: Reader) -> list[PluginView]:
        """Those that are installed, and those that can be."""
        return [_plugin(one) for one in await office.plugins(visitor)]

    @router.get("/plugins/{name}")
    async def read_plugin(visitor: Reader, name: str) -> PluginView:
        return await shown_plugin(visitor, name)

    @router.post("/plugins", status_code=201, openapi_extra=zipped)
    async def upload_plugin(visitor: Admin, request: Request) -> PluginView:
        """Put a plugin into the list, as a zip file, or a new version of one that somebody
        uploaded. It does nothing until it is installed or updated."""
        try:
            files = await asyncio.to_thread(unzip, await sent_file(request), True)
        except BadSkill as error:
            raise Refused(str(error)) from None
        return await shown_plugin(visitor, await office.upload_plugin(visitor, files))

    @router.post("/plugins/{name}/install")
    async def install_plugin(visitor: Admin, name: str, body: Answers) -> PluginView:
        return await change_plugin(visitor, "install_plugin", name, answers=body.answers)

    @router.post("/plugins/{name}/finish")
    async def finish_plugin(visitor: Admin, name: str) -> PluginView:
        """Switch on its tools and add its agents, once you are signed in where it needs that."""
        return await change_plugin(visitor, "finish_plugin", name)

    @router.post("/plugins/{name}/update")
    async def update_plugin(visitor: Admin, name: str, body: Answers) -> PluginView:
        return await change_plugin(visitor, "update_plugin", name, answers=body.answers)

    @router.post("/plugins/{name}/remove", status_code=204)
    async def remove_plugin(visitor: Admin, name: str, keep_agents: bool = True) -> None:
        """Remove it from this server. It stays in the list."""
        await shown_plugin(visitor, name)
        await change(visitor, "remove_plugin", {"name": name, "keep_agents": keep_agents})

    @router.delete("/plugins/{name}", status_code=204)
    async def drop_plugin(visitor: Admin, name: str) -> None:
        """Take one that somebody uploaded off the list."""
        await shown_plugin(visitor, name)
        await office.drop_plugin(visitor, name)

    return router


def _plugin(row: PluginRow) -> PluginView:
    one, there = row.plugin, row.installed
    return PluginView(
        **{name: getattr(one, name) for name in ("name", "title", "version", "about")},
        added_by=row.added_by,
        installed_by=there.installed_by if there else "",
        installed_at=there.installed_at if there else None,
        is_newer=row.is_newer,
        steps=[to_you(step.text) for step in row.steps],
        questions={each.key: each.ask for each in (row.other or one).questions},
        adds=row.text,
    )


def _skill(row: SkillRow) -> SkillView:
    fields = {name: getattr(row, name) for name in SkillView.model_fields if hasattr(row, name)}
    fields |= asdict(row.header)
    fields["files"] = {path: one.size for path, one in row.files.items()}
    return SkillView(**fields)


def _connection(link: Link) -> ConnectionView:
    one = link.connection
    return ConnectionView(
        name=one.name,
        title=link.title,
        group=link.group,
        about=link.about,
        is_ready=link.is_ready,
        url=one.url,
        links_to=one.links_to,
        sign_in=one.sign_in,
        added_by=one.added_by,
        agents=link.agents,
        tools=[ToolView(**{f: getattr(t, f) for f in ToolView.model_fields}) for t in link.tools],
        problem=to_you(link.problem),
    )
