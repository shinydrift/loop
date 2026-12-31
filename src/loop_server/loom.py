"""Business data from Loom, https://github.com/shinydrift/loom-ontology, for agents.

Loom runs as a part of its own and decides what each person may see. loop tells it who is asking
with a token that it signs for each call, so nothing that a model writes can change that. The tools
are read from a file instead of asked for each time: so nobody can change what agents are told
about them. Those that change something are in edits.py.
"""

import json
import os
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastmcp import Client
from fastmcp.client.auth import BearerAuth
from langchain_core._api import suppress_langchain_beta_warning
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from langgraph.config import get_config
from mcp.types import Tool
from psycopg_pool import AsyncConnectionPool

from loop_server.config import Settings
from loop_server.guard import RUN_KEY
from loop_server.origins import with_origins
from loop_server.services import LOOM_PREFIX, make_private, person_of

with suppress_langchain_beta_warning():
    from langchain.mcp import as_langchain_tool

# As in loom/loom.yaml.
ISSUER, AUDIENCE = "loop", "loom"
TOKEN_SECONDS = 60
CALL_SECONDS = 60

READS = re.compile(r"traverse|(get|search|list|match)_\w+")
# Who changed something, when and why.
HISTORY = "list_object_changes"
# One for each action that Loom's owner describes.
CHANGES = re.compile(r"run_\w+")

INSTRUCTIONS = """

Business data is in Loom, which has: {kinds}. You cannot read it yourself. When someone wants to
know something from it, ask an agent that has "loom" in its tools. If there is none, say that you
cannot look it up, and that an agent can be made for it."""


@dataclass(frozen=True)
class Loom:
    url: str
    key_file: Path
    tools: Sequence[Tool]
    # The web application, for links to conversations.
    ui_url: str = ""

    def token(self, person: str) -> str:
        return sign(self.key_file, AUDIENCE, person)

    @property
    def kinds(self) -> list[str]:
        """What it has data about, such as "support ticket"."""
        names = [tool.name for tool in self.tools if tool.name.startswith("get_")]
        return [name.removeprefix("get_").replace("_", " ") for name in names]

    @property
    def reads(self) -> list[Tool]:
        return [tool for tool in self.tools if READS.fullmatch(tool.name)]

    @property
    def changes(self) -> list[Tool]:
        return [tool for tool in self.tools if CHANGES.fullmatch(tool.name)]

    async def current_tools(self) -> list[dict[str, Any]]:
        """The tools that Loom has now, to be saved in the file."""
        async with Client(self.url, auth=BearerAuth(self.token("loop")), timeout=20) as client:
            tools = await client.list_tools()
        return [
            tool.model_dump(mode="json", by_alias=True, include=set(_KEPT))
            for tool in tools
            if _known(tool)
        ]


def _known(tool: Tool) -> bool:
    return bool(READS.fullmatch(tool.name) or CHANGES.fullmatch(tool.name))


def sign(key_file: Path, audience: str, person: str, **more: str) -> str:
    """A token that says who is asking, for one of loop's Looms."""
    key = _load_key(key_file)
    ends = int(time.time()) + TOKEN_SECONDS
    claims = {**more, "iss": ISSUER, "aud": audience, "sub": person, "exp": ends}
    return jwt.encode(claims, key, "ES256", headers={"kid": _public(key)["kid"]})


class Unavailable(Exception):
    """Loom did not answer, or not as expected."""


async def ask_loom(
    url: str,
    key_file: Path,
    audience: str,
    person: str | None,
    name: str,
    arguments: dict[str, Any],
    seconds: float,
    **claims: str,
) -> dict[str, Any]:
    """Call one of its tools from loop's own code, and get what it returns."""
    try:
        token = sign(key_file, audience, person or "api", **claims)
        async with Client(url, auth=BearerAuth(token), timeout=seconds) as client:
            result = await client.call_tool(name, arguments)
        return json.loads(result.content[0].text)
    except Exception as error:
        # Whatever it is, agents have to go on without. The token is in none of these errors.
        raise Unavailable(f"{type(error).__name__}: {error}") from error


_KEPT = ("name", "description", "input_schema")


def make_loom(settings: Settings) -> Loom | None:
    if not settings.loom_url:
        return None
    try:
        tools = [Tool.model_validate(tool) for tool in json.loads(settings.loom_tools.read_text())]
    except (OSError, ValueError) as error:
        raise ValueError(
            f"LOOP_LOOM_TOOLS: {settings.loom_tools} is not a list of tools "
            f"({type(error).__name__})."
        ) from None
    if other := [tool.name for tool in tools if not _known(tool)]:
        raise ValueError(f"LOOP_LOOM_TOOLS: {other[0]} neither reads nor is an action.")
    return Loom(settings.loom_url, settings.loom_key_file, tools, settings.ui_url)


def loom_tools(pool: AsyncConnectionPool, loom: Loom) -> list[BaseTool]:
    return [_as_person(tool, pool, loom) for tool in loom.reads]


def _as_person(remote: Tool, pool: AsyncConnectionPool, loom: Loom) -> BaseTool:
    async def call(**arguments: Any) -> Any:
        run_id = UUID(get_config()["metadata"][RUN_KEY])
        person = await person_of(pool, run_id)
        # Loom may show each person something else, and holds text that customers wrote.
        await make_private(pool, run_id, person, "loom")
        try:
            token = loom.token(person)
        except OSError:
            raise ToolException("Loom has no key to know people by. Tell them.") from None
        client = Client(loom.url, auth=BearerAuth(token), timeout=CALL_SECONDS)
        content, _ = await (await as_langchain_tool(remote, client)).coroutine(**arguments)
        if remote.name == HISTORY and len(content) == 1 and content[0]["type"] == "text":
            async with pool.connection() as conn:
                text = await with_origins(conn, content[0]["text"], person, loom.ui_url)
            return [{**content[0], "text": text}]
        return content

    return StructuredTool(
        name=f"{LOOM_PREFIX}{remote.name}",
        description=f"Loom: {remote.description}",
        args_schema=remote.input_schema,
        coroutine=call,
        handle_tool_error=True,
    )


def write_keys(private: Path, public: Path) -> None:
    """Make the key that loop signs with, unless there is one, and what Loom checks it with."""
    if not private.exists():
        pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        _write(private, pem, 0o600)
    _write(public, json.dumps({"keys": [_public(_load_key(private))]}).encode(), 0o644)


def _write(path: Path, content: bytes, mode: int) -> None:
    new = path.with_name(f"{path.name}.new")
    new.unlink(missing_ok=True)
    with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "wb") as file:
        file.write(content)
    new.replace(path)


def _load_key(path: Path) -> ec.EllipticCurvePrivateKey:
    return serialization.load_pem_private_key(path.read_bytes(), None)


def _public(key: ec.EllipticCurvePrivateKey) -> dict[str, str]:
    public = jwt.algorithms.ECAlgorithm.to_jwk(key.public_key(), as_dict=True)
    # Named after itself, so that Loom notices when there is a new one.
    return {**public, "kid": public["x"][:16], "alg": "ES256", "use": "sig"}
