"""What is one person's own in the web application: the accounts that they connected, their notes,
the work that they booked, and what waits for their answer.

Nobody else sees any of it here, not even admins. The rules are those of the same in Slack.
"""

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import httpx2
from psycopg.rows import class_row
from psycopg_pool import AsyncConnectionPool

from loop_server.connections import Connection, Connections, Unreachable
from loop_server.custom import CustomAgent, CustomAgents, Refused
from loop_server.db import NotPending, RunQueue
from loop_server.memory import BadNote, Memory, Note
from loop_server.oauth import Failed
from loop_server.questions import Asked, waiting
from loop_server.schedules import SCHEDULE, Schedule
from loop_server.signin import GITHUB, MAIL, Code, SignInFailed, SignIns, not_installed

log = logging.getLogger(__name__)

TOO_LATE = "That is no longer waiting for an answer."
MAX_KEY = 5_000


@dataclass(frozen=True)
class Account:
    """A system that people sign in to with an account of their own."""

    service: str
    name: str
    about: str
    how: str  # link, code or key
    account: str = ""
    connected_at: datetime | None = None
    # Why it cannot be connected on this server.
    problem: str = ""


@dataclass
class Typing:
    """A sign-in at GitHub that waits for the person to type in a code there."""

    code: Code
    task: asyncio.Task | None = None
    problem: str = ""


class Personal:
    def __init__(
        self,
        pool: AsyncConnectionPool,
        agents: CustomAgents,
        sign_ins: SignIns | None,
        connections: Connections,
    ) -> None:
        self.pool = pool
        self.agents = agents
        self.sign_ins = sign_ins
        self.connections = connections
        self.queue = RunQueue(pool)
        self.memory = Memory(pool)
        self.typing: dict[str, Typing] = {}

    def close(self) -> None:
        for one in self.typing.values():
            if one.task:
                one.task.cancel()

    # Accounts

    async def accounts(self, person: str) -> list[Account]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select service, account, connected_at from sign_ins where person = %s", (person,)
            )
            there = {row["service"]: row for row in await cur.fetchall()}
        ins = self.sign_ins
        missing = "" if ins else "Sign-ins are not set up on this server yet"
        mail_on = await ins.mail_on() if ins else set()
        github_on = bool(ins) and await ins.github_on()
        about = "New email can start an agent of yours, to draft replies"
        found = [
            *((mail.key, mail.title, about, "link") for mail in MAIL.values()),
            (GITHUB, "GitHub", "Reads code, issues and pull requests, only for you", "code"),
        ]
        problems = {
            **{
                key: missing
                or ("" if key in ins.mail else "Not set up on this server yet")
                or ("" if key in mail_on else "Its plugin is not installed yet")
                for key in MAIL
            },
            GITHUB: missing
            or ("" if ins.github else "Not set up on this server yet")
            or ("" if github_on else "Its plugin is not installed yet"),
        }
        for one in await self.connections.all():
            if one.sign_in not in ("none", GITHUB):
                how = "key" if one.sign_in == "key" else "link"
                found.append((one.service, one.name, one.url, how))
                problems[one.service] = missing
        return [
            Account(
                service,
                name,
                about,
                how,
                there[service]["account"] if service in there else "",
                there[service]["connected_at"] if service in there else None,
                problems[service],
            )
            for service, name, about, how in found
        ]

    async def _connection(self, service: str) -> Connection:
        connection = await self.connections.of_service(service)
        if connection is None:
            raise Refused("There is no such system.")
        return connection

    def _ready(self) -> SignIns:
        if self.sign_ins is None:
            raise Refused("Sign-ins are not set up on this server yet.")
        return self.sign_ins

    async def connect(self, person: str, service: str) -> str | None:
        """Where they go on, or None if they have to type in a code first."""
        ins = self._ready()
        if service == GITHUB:
            await self._begin_code(person)
            return None
        if service in MAIL:
            if service not in ins.mail:
                raise Refused(f"{MAIL[service].title} sign-in is not set up on this server yet.")
            try:
                return await ins.start_link(person, service)
            except SignInFailed as error:
                raise Refused(str(error)) from None
        connection = await self._connection(service)
        if connection.sign_in != "account":
            raise Refused(f"{connection.name} takes no such sign-in.")
        try:
            link = await self.connections.start_link(connection, person)
        except (Failed, httpx2.HTTPError) as error:
            raise Refused(f"The sign-in for {connection.name} did not begin. {error}") from None
        if link is None:
            raise Refused(
                f"{connection.name} does not let loop introduce itself. An admin first has to set "
                "up an app there, and enter it on the page of this connection."
            )
        return link

    async def save_key(self, person: str, service: str, key: str) -> None:
        self._ready()
        connection = await self._connection(service)
        key = key.strip()
        if connection.sign_in != "key" or not 1 <= len(key) <= MAX_KEY:
            raise Refused("Give the key that you got there.")
        try:
            await self.connections.save_key(connection, person, key)
        except Unreachable:
            raise Refused(f"{connection.name} does not accept this key, or is away.") from None

    async def set_app(self, name: str, client_id: str, secret: str) -> None:
        """What an admin got when they set up an app at a service by hand."""
        self._ready()
        connection = await self.connections.named(name)
        if connection is None or connection.sign_in != "account" or not client_id.strip():
            raise Refused("Give the id that you got for the app.")
        try:
            await self.connections.set_app(connection, client_id.strip(), secret.strip() or None)
        except (Failed, httpx2.HTTPError) as error:
            raise Refused(f"That was not saved. {error}") from None

    async def disconnect(self, person: str, service: str) -> None:
        ins = self._ready()
        if service == GITHUB:
            self._end_typing(person)
        await ins.drop_link(person, service)
        if not await ins.forget(person, service):
            raise Refused("That is not connected.")

    async def _begin_code(self, person: str) -> None:
        if self.sign_ins.github is None:
            raise Refused("GitHub sign-in is not set up on this server yet.")
        if not await self.sign_ins.github_on():
            raise Refused(not_installed(GITHUB, "GitHub"))
        self._end_typing(person)
        try:
            code = await self.sign_ins.github.begin()
        except Exception:
            log.exception("could not begin a GitHub sign-in")
            raise Refused("GitHub did not answer as expected. Try again later.") from None
        typing = self.typing[person] = Typing(code)
        typing.task = asyncio.create_task(self._finish_code(person, typing))

    def _end_typing(self, person: str) -> None:
        """A code asked for earlier must not connect anything after this."""
        if (earlier := self.typing.pop(person, None)) and earlier.task:
            earlier.task.cancel()

    async def _finish_code(self, person: str, typing: Typing) -> None:
        github = self.sign_ins.github
        try:
            tokens = await github.wait(typing.code)
            await github.check_owner(tokens["access_token"], person)
            account = await github.account(tokens["access_token"])
            await self.sign_ins.save(person, account, tokens)
            self.typing.pop(person, None)
        except SignInFailed as error:
            typing.problem = str(error).replace('Say "connect github" to get', "Connect again for")
        except Exception:
            log.exception("could not finish a GitHub sign-in")
            typing.problem = "Something went wrong with the sign-in. Try again."

    # Notes and booked work

    async def notes(self, person: str) -> list[Note]:
        return (await self.memory.notes(person))[::-1]

    async def add_note(self, person: str, text: str) -> None:
        try:
            await self.memory.add(person, text)
        except BadNote as error:
            raise Refused(str(error)) from None

    async def remove_note(self, person: str, id: str) -> None:
        # The largest number that Postgres has for it.
        is_id = id.isdecimal() and len(id) < 19
        if not is_id or not await self.memory.set_removed(person, int(id), True):
            raise Refused("There is no such note.")

    async def booked(self, person: str) -> list[Schedule]:
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(Schedule))
            await cur.execute(
                f"select {SCHEDULE} from schedules where requested_by = %s and ended_at is null "
                "order by next_at",
                (person,),
            )
            return await cur.fetchall()

    async def cancel(self, person: str, id: UUID) -> None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "update schedules set ended_at = now() "
                "where id = %s and requested_by = %s and ended_at is null",
                (id, person),
            )
            if not cur.rowcount:
                raise Refused("There is no such booked work.")

    # What waits for them

    async def asked(self, person: str) -> list[Asked]:
        return await waiting(self.pool, person)

    async def answer(self, person: str, run_id: UUID, id: UUID, approve: bool) -> None:
        run = await self.queue.get(run_id)
        if run is None or run.requested_by != person:
            raise Refused(TOO_LATE)
        try:
            decided = await self.queue.decide(run_id, id, approve, decided_by=person)
        except NotPending:
            decided = None
        if decided is None:
            raise Refused(TOO_LATE)

    async def wants_to_run(self, person: str) -> Sequence[CustomAgent]:
        """Agents that somebody else set to run as them, before they agreed."""
        return [agent for agent in await self.agents.all() if agent.waits_for == person]


def shown_code(typing: Typing | None) -> dict[str, Any] | None:
    if typing is None:
        return None
    is_over = bool(typing.problem)
    return {
        "code": "" if is_over else typing.code.user_code,
        "url": typing.code.url,
        "minutes": round(typing.code.expires_in / 60),
        "problem": typing.problem,
    }
