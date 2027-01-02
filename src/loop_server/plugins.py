"""Plugins: packages that describe an agent and what it needs, which admins install on demand.

A plugin holds no code for loop to run. It is a folder in the format of Claude's plugins: its name
in .claude-plugin/plugin.json, connections to other systems in .mcp.json, and skills in skills/.
What only loop knows is in loop.yaml: agents, how tools may be used, a mail service to switch on,
and questions to ask when it is installed. See plugin_admin.py for how admins install one.
"""

import asyncio
import hashlib
import io
import json
import re
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from functools import cache
from pathlib import PurePosixPath
from typing import Any, Literal
from uuid import UUID, uuid4

import yaml
from psycopg.errors import UniqueViolation
from psycopg.rows import class_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from loop_server.connections import NAME as CONNECTION
from loop_server.custom import MAX_SKILLS, Refused
from loop_server.custom import NAME as AGENT
from loop_server.db import clean
from loop_server.skills import CATALOGUE, MAIN, BadSkill, Package, package, unzip

MANIFEST, SERVERS, EXTRA = ".claude-plugin/plugin.json", ".mcp.json", "loop.yaml"
NAME = r"[a-z0-9]+(-[a-z0-9]+)*"
MAX_NAME = 64
MAX_ANSWER = 2_000
# Where a question's answer goes in the instructions of an agent.
GAP = re.compile(r"\{\{ *([a-z][a-z0-9_]*) *\}\}")
# What else Claude's plugins can have. loop runs none of it.
UNUSED = {
    "agents": "agents in Claude's own format",
    "commands": "commands",
    "hooks": "hooks",
    "monitors": "monitors",
    "output-styles": "output styles",
    "themes": "themes",
    "bin": "programs",
    "scripts": "programs",
    ".lsp.json": "language servers",
    "settings.json": "settings",
}
IN_MANIFEST = {"commands", "agents", "hooks", "lspServers", "outputStyles", "monitors", "themes"}


class BadPlugin(Exception):
    """The message says what is wrong with it, for people and agents."""


class Part(BaseModel):
    # So that a typing error is not left out without a word.
    model_config = ConfigDict(extra="forbid")


class Uses(Part):
    """What an admin is asked to allow for a connection of .mcp.json."""

    links_to: str | None = None
    tools: dict[str, Literal["ask", "at_once", "always"]] = {}


class Question(Part):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,29}$")
    ask: str = Field(min_length=1, max_length=300)
    optional: bool = False


class Template(Part):
    """An agent that the plugin brings."""

    name: str = Field(pattern=f"^{AGENT}$")
    instructions: str = Field(min_length=1, max_length=8_000)
    tools: list[str] = []
    skills: list[str] = Field(default=[], max_length=MAX_SKILLS)
    watch_inbox: bool = False
    # New pull requests in these start it. It is left out if an answer that they need is empty.
    watch_repositories: list[str] = []
    without_notes: bool = False

    @field_validator("instructions")
    @classmethod
    def is_plain(cls, value: str) -> str:
        return clean(value).strip()


class Extra(Part):
    title: str = Field(default="", max_length=80)
    mail: Literal["gmail", "outlook"] | None = None
    # Whether people can connect their GitHub because of it.
    github: bool = False
    connections: dict[str, Uses] = {}
    questions: list[Question] = Field(default=[], max_length=10)
    agents: list[Template] = Field(default=[], max_length=5)


@dataclass(frozen=True)
class Wanted:
    """A connection that the plugin needs, and how its tools should be used."""

    url: str
    links_to: str | None
    tools: Mapping[str, str]


@dataclass(frozen=True)
class Plugin:
    name: str
    title: str
    version: str
    about: str
    author: str
    mail: str | None
    github: bool
    connections: Mapping[str, Wanted]
    skills: Mapping[str, Package]
    questions: Sequence[Question]
    agents: Sequence[Template]
    # What is in it that loop does not use, in words.
    unused: Sequence[str]
    # Another one whenever any of its files is another one.
    hash: str
    files: Mapping[str, bytes] = field(repr=False, default_factory=dict)

    def filled(self, one: Template, answers: Mapping[str, str]) -> dict[str, Any] | None:
        """The agent, with the answers where they go. None if it should watch repositories, and
        nobody named one."""
        empty = {each.key: "" for each in self.questions if each.optional}

        def fill(text: str) -> str:
            # All at once, so that an answer cannot hold a gap of its own.
            return GAP.sub(lambda found: {**empty, **answers}.get(found[1], found[0]), text)

        watched = re.split(r"[\s,]+", " ".join(map(fill, one.watch_repositories)).lower())
        made = {**one.model_dump(), "instructions": fill(one.instructions)}
        made["watch_repositories"] = sorted({*filter(None, watched)})
        if one.watch_repositories and not made["watch_repositories"]:
            return None
        return made


def read_plugin(files: Mapping[str, bytes]) -> Plugin:
    """The plugin in these files, which may be in a folder. Raises BadPlugin."""
    found = [path for path in files if f"/{path}".endswith(f"/{MANIFEST}")]
    if not found:
        raise BadPlugin(f"There is no {MANIFEST} in it, so it is not a plugin.")
    if len(found) > 1:
        raise BadPlugin("There is more than one plugin in it. Upload one at a time.")
    root = found[0].removesuffix(MANIFEST)
    files = {path.removeprefix(root): data for path, data in files.items() if path.startswith(root)}
    about = _mapping(files, MANIFEST)
    name = str(about.get("name", ""))
    if not re.fullmatch(NAME, name) or len(name) > MAX_NAME:
        raise BadPlugin(
            f"The name has to be lower-case letters, digits and single dashes, up to {MAX_NAME} "
            "characters."
        )
    try:
        extra = Extra.model_validate(_mapping(files, EXTRA) if EXTRA in files else {})
    except ValidationError as error:
        problems = [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()]
        raise BadPlugin(f"{EXTRA}: {'; '.join(problems)}") from None
    unused = {UNUSED[top] for path in files if (top := path.partition("/")[0]) in UNUSED}
    unused |= {f'"{one}" of its {MANIFEST}' for one in IN_MANIFEST if about.get(one)}
    connections = _connections(files, about, extra, unused)
    author = about.get("author") or ""
    plugin = Plugin(
        name=name,
        title=_line(extra.title) or name,
        version=_line(about.get("version") or "")[:40],
        about=_line(about.get("description") or "")[:1_000],
        author=_line(author.get("name", "") if isinstance(author, dict) else author)[:100],
        mail=extra.mail,
        github=extra.github,
        connections=connections,
        skills=_skills(files),
        questions=extra.questions,
        agents=extra.agents,
        unused=sorted(unused),
        hash=_hash(files),
        files=files,
    )
    _check(plugin)
    return plugin


def _mapping(files: Mapping[str, bytes], path: str) -> dict[str, Any]:
    try:
        text = files[path].decode()
        found = yaml.safe_load(text) if path.endswith(".yaml") else json.loads(text)
    except (ValueError, RecursionError, yaml.YAMLError) as error:
        raise BadPlugin(f"{path} cannot be read: {_line(error)[:300]}") from None
    if not isinstance(found, dict):
        raise BadPlugin(f"{path} cannot be read.")
    return found


def _connections(
    files: Mapping[str, bytes], about: Mapping[str, Any], extra: Extra, unused: set[str]
) -> dict[str, Wanted]:
    servers = _mapping(files, SERVERS) if SERVERS in files else {}
    servers = servers.get("mcpServers", servers)
    inside = about.get("mcpServers")
    if isinstance(inside, dict):
        servers = {**inside, **servers} if isinstance(servers, dict) else servers
    elif inside:
        unused.add(f"the connections that its {MANIFEST} has elsewhere")
    if not isinstance(servers, dict):
        raise BadPlugin(f"{SERVERS} cannot be read.")
    found = {}
    for key, one in servers.items():
        shown = _line(key)[:60]
        if not isinstance(one, dict):
            raise BadPlugin(f"{SERVERS} cannot be read.")
        if "url" not in one:
            unused.add(f"the program {shown}, as loop only connects to systems with an address")
            continue
        if one.get("type", "http") not in ("http", "streamable-http") or one.get("headers"):
            unused.add(f"the connection {shown}, as loop cannot sign in there in its way")
            continue
        name = re.sub(r"[^a-z0-9]", "", str(key).lower())
        if not re.fullmatch(CONNECTION, name) or name in found:
            raise BadPlugin(f"The connection {shown} needs a name of 2 to 20 letters and digits.")
        uses = extra.connections.get(name, Uses())
        found[name] = Wanted(str(one["url"]), uses.links_to, uses.tools)
    if missing := set(extra.connections) - set(found):
        raise BadPlugin(f"{EXTRA} names {min(missing)}, which is not a connection in {SERVERS}.")
    return found


def _skills(files: Mapping[str, bytes]) -> dict[str, Package]:
    found = {}
    for path in files:
        parts = PurePosixPath(path).parts
        if len(parts) != 3 or parts[0] != "skills" or parts[2] != MAIN:
            continue
        folder = f"skills/{parts[1]}/"
        inside = {one[len(folder) :]: data for one, data in files.items() if one.startswith(folder)}
        try:
            one = package(inside)
        except BadSkill as error:
            raise BadPlugin(f"The skill in {folder} cannot be used: {error}") from None
        if one.name in found:
            raise BadPlugin(f"The skill {one.name} is in it twice.")
        found[one.name] = one
    return found


def _check(plugin: Plugin) -> None:
    keys = [one.key for one in plugin.questions]
    names = [one.name for one in plugin.agents]
    if len(set(keys)) < len(keys) or len(set(names)) < len(names):
        raise BadPlugin(f"{EXTRA} has two questions or agents of the same name.")
    for one in plugin.agents:
        text = " ".join((one.instructions, *one.watch_repositories))
        if gaps := {found[1] for found in GAP.finditer(text)} - set(keys):
            raise BadPlugin(f"The agent {one.name} needs {min(gaps)}, which no question asks for.")
        for tool in one.tools:
            name, _, which = tool.partition(":")
            if name in plugin.connections and which and which not in plugin.connections[name].tools:
                raise BadPlugin(f"The agent {one.name} has {tool}, which {EXTRA} does not allow.")
    nothing = not (
        plugin.mail or plugin.github or plugin.connections or plugin.skills or plugin.agents
    )
    if nothing:
        raise BadPlugin("There is nothing in it that loop can use.")


def _line(text: Any) -> str:
    return " ".join(clean(str(text)).split())


def _hash(files: Mapping[str, bytes]) -> str:
    found = hashlib.sha256()
    for path in sorted(files):
        found.update(f"{path}\0{len(files[path])}\0".encode() + files[path])
    return found.hexdigest()


def pack(files: Mapping[str, bytes]) -> bytes:
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, data in sorted(files.items()):
            archive.writestr(path, data)
    return held.getvalue()


def unpack(data: bytes) -> Plugin:
    try:
        return read_plugin(unzip(data, hidden=True))
    except BadSkill as error:
        raise BadPlugin(str(error)) from None


@cache
def shipped() -> dict[str, Plugin]:
    """Those that come with loop."""
    found = [
        read_plugin(
            {
                path.relative_to(folder).as_posix(): path.read_bytes()
                for path in folder.rglob("*")
                if path.is_file()
            }
        )
        for folder in sorted(CATALOGUE.iterdir())
    ]
    return {one.name: one for one in found}


@dataclass(frozen=True)
class Listed:
    """A plugin that can be installed. added_by: who uploaded it, or nobody if loop brings it."""

    plugin: Plugin
    added_by: str = ""


@dataclass(frozen=True)
class Added:
    """What a plugin added here."""

    # The id of each connection, by name. Not of one that was there before.
    connections: Mapping[str, str] = field(default_factory=dict)
    # The tools that were switched on for it, by connection. What an admin does later stays.
    tools: Mapping[str, Sequence[str]] = field(default_factory=dict)
    # What tells whether somebody changed a skill since. Not for one that was there before.
    skills: Mapping[str, str] = field(default_factory=dict)
    # The same for agents, by their name in the plugin, as {"id", "made"}. None for one that was
    # there before, or that an admin did not want.
    agents: Mapping[str, Mapping[str, str] | None] = field(default_factory=dict)


@dataclass(frozen=True)
class Installed:
    id: UUID
    name: str
    data: bytes | None
    answers: dict[str, str]
    mail: str | None
    added: dict[str, Any]
    installed_by: str
    installed_at: datetime
    updated_at: datetime

    @property
    def has(self) -> Added:
        return Added(**self.added)

    @property
    def plugin(self) -> Plugin:
        """As it was approved."""
        return unpack(self.data) if self.data else shipped()[self.name]


_INSTALLED = (
    "select id, name, data, answers, mail, added, installed_by, installed_at, updated_at "
    "from plugins where removed_at is null"
)


class Plugins:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    async def listed(self) -> dict[str, Listed]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("select name, data, added_by from plugin_uploads")
            rows = await cur.fetchall()
        found = {name: Listed(one) for name, one in shipped().items()}
        for row in rows:
            try:
                one = await asyncio.to_thread(unpack, bytes(row["data"]))
            except BadPlugin:
                continue  # From an older version of loop, which took what this one does not.
            found.setdefault(one.name, Listed(one, row["added_by"]))
        return dict(sorted(found.items(), key=lambda one: one[1].plugin.title.lower()))

    async def upload(self, plugin: Plugin, person: str) -> None:
        if plugin.name in shipped():
            raise Refused(f"A plugin called {plugin.name} comes with loop. Choose another name.")
        async with self.pool.connection() as conn:
            await conn.execute(
                "insert into plugin_uploads (name, data, added_by) values (%s, %s, %s) "
                "on conflict (name) do update set data = excluded.data, "
                "added_by = excluded.added_by, added_at = now()",
                (plugin.name, pack(plugin.files), person),
            )

    async def drop_upload(self, name: str) -> bool:
        async with self.pool.connection() as conn:
            cur = await conn.execute("delete from plugin_uploads where name = %s", (name,))
            return cur.rowcount > 0

    async def installed(self) -> dict[str, Installed]:
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(Installed))
            await cur.execute(f"{_INSTALLED} order by name")
            return {one.name: one for one in await cur.fetchall()}

    async def install(
        self, plugin: Plugin, answers: Mapping[str, str], added: Added, person: str
    ) -> Installed:
        try:
            async with self.pool.connection() as conn:
                await conn.execute(
                    "insert into plugins (id, name, data, answers, mail, added, installed_by) "
                    "values (%s, %s, %s, %s, %s, %s, %s)",
                    (
                        *(uuid4(), plugin.name, pack(plugin.files), Jsonb(dict(answers))),
                        *(plugin.mail, Jsonb(asdict(added)), person),
                    ),
                )
        except UniqueViolation:
            raise Refused("Somebody else just installed it.") from None
        return (await self.installed())[plugin.name]

    async def update(self, id: UUID, plugin: Plugin, answers: Mapping[str, str]) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "update plugins set data = %s, answers = %s, mail = %s, updated_at = now() "
                "where id = %s",
                (pack(plugin.files), Jsonb(dict(answers)), plugin.mail, id),
            )

    async def note(self, id: UUID, added: Added) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "update plugins set added = %s where id = %s", (Jsonb(asdict(added)), id)
            )

    async def remove(self, id: UUID) -> None:
        async with self.pool.connection() as conn:
            await conn.execute("update plugins set removed_at = now() where id = %s", (id,))
