"""Wakes work items when the record that they are about changes in Loom.

Loom can say what changed since somebody last asked, whoever changed it: an agent, a data load or
another program. loop asks every few seconds, without a model, for the records of all open items,
and hands what it hears to Work.notify().

It asks as the owner of each item. So nobody hears of a change that Loom would not show them. An
item is not woken by what was changed in a conversation that worked on it.
"""

import asyncio
import logging
from collections import defaultdict
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx2
from mcp import Client, Method
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp.types import (
    INVALID_PARAMS,
    METHOD_NOT_FOUND,
    PaginatedRequestParams,
    RequestParams,
    Result,
)
from psycopg import AsyncConnection, Rollback
from psycopg_pool import AsyncConnectionPool

from loop_server.custom import Refused
from loop_server.loom import Loom, Unavailable
from loop_server.wording import words
from loop_server.work import Item, Work

log = logging.getLogger(__name__)

EVENT = "object.changed"
PAUSE = 10
# While Loom does not answer, the pause doubles up to this. A Loom without the feed is asked again
# after the same time, as somebody could have switched it on.
LONGEST_PAUSE = 300
ANSWER_SECONDS = 30
# In a row, for one person and type.
MOST_ANSWERS = 10
# Loom shows a change a moment before it tells the agent that made it that it is done. So one that
# nobody here seems to have made is left for the next time while it is so new.
SETTLED = timedelta(seconds=5)
MOST_NAMES = 20


class PollParams(RequestParams):
    name: str = EVENT
    arguments: dict[str, Any]
    cursor: str | None = None


class Polled(Result):
    events: list[dict[str, Any]]
    cursor: str
    truncated: bool = False
    has_more: bool = False


class Listed(Result):
    events: list[dict[str, Any]]


LIST = Method("events/list", PaginatedRequestParams, Listed)
POLL = Method("events/poll", PollParams, Polled, name_param="name")


class NotOffered(Exception):
    """This Loom does not say what changed."""


class Changes:
    def __init__(self, pool: AsyncConnectionPool, loom: Loom) -> None:
        self.pool = pool
        self.loom = loom
        self.work = Work(pool)

    async def serve(self, stop: asyncio.Event) -> None:
        pause, was_well = PAUSE, True
        while not stop.is_set():
            try:
                await self.look()
                if not was_well:
                    log.info("Loom says again what changed")
                pause, was_well = PAUSE, True
            except NotOffered:
                if was_well:
                    log.info("Loom does not say what changed, so that wakes no work item")
                pause, was_well = LONGEST_PAUSE, False
            except Exception as error:
                if was_well:
                    known = isinstance(error, Unavailable)
                    log.warning("could not ask Loom what changed: %s", error, exc_info=not known)
                pause, was_well = min(pause * 2, LONGEST_PAUSE), False
            try:
                await asyncio.wait_for(stop.wait(), pause)
            except TimeoutError:
                pass

    async def look(self) -> None:
        """Ask once for everybody."""
        followed: dict[str, list[Item]] = defaultdict(list)
        async with self.pool.connection() as conn:
            cur = await conn.execute("select person from leavers")
            left = {row["person"] for row in await cur.fetchall()}
        for item in await self.work.followed():
            if item.owner not in left:
                followed[item.owner].append(item)
        in_use = []
        for person, items in followed.items():
            async with self.connected(person) as client:
                for object_type, its_items in _by_type(items, await _types(client)).items():
                    in_use.append(f"{person}\n{object_type}")
                    try:
                        await self._catch_up(client, person, object_type, its_items)
                    except MCPError as error:
                        # Loom works, so the others can go on.
                        log.warning("Loom could not say what changed in %s: %s", object_type, error)
        async with self.pool.connection() as conn:
            # Or the next item about such a record would hear of what was long before it.
            await conn.execute(
                "delete from loom_places where person || E'\\n' || object_type <> all(%s)",
                (in_use,),
            )

    @asynccontextmanager
    async def connected(self, person: str) -> AsyncIterator[Client]:
        problem = None
        try:
            headers = {"Authorization": f"Bearer {self.loom.token(person)}"}
            async with (
                httpx2.AsyncClient(headers=headers, timeout=ANSWER_SECONDS) as http,
                Client(
                    streamable_http_client(self.loom.url, http_client=http),
                    read_timeout_seconds=ANSWER_SECONDS,
                ) as client,
            ):
                try:
                    yield client
                except Exception as error:
                    # Kept, as closing the connection would wrap it in a group.
                    problem = error
        except Exception as error:
            raise Unavailable(f"{type(error).__name__}: {error}") from error
        if isinstance(problem, MCPError) and problem.error.code == METHOD_NOT_FOUND:
            raise NotOffered from problem
        if problem:
            raise problem

    async def _catch_up(
        self, client: Client, person: str, object_type: str, items: Sequence[Item]
    ) -> None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select cursor from loom_places where person = %s and object_type = %s",
                (person, object_type),
            )
            row = await cur.fetchone()
        cursor = row and row["cursor"]
        keys = sorted({item.about_key for item in items})
        for _ in range(MOST_ANSWERS):
            try:
                found = await ask_what_changed(client, object_type, keys, cursor)
            except MCPError as error:
                if error.error.code != INVALID_PARAMS:
                    raise
                # What an agent took for the id of a record may be none. The rest can go on.
                keys = [key for key in keys if await _is_key(client, object_type, key)]
                if not keys:
                    return
                found = await ask_what_changed(client, object_type, keys, cursor)
            is_first = False
            async with self.pool.connection() as conn, conn.transaction():
                if cursor and not await self._tell(conn, object_type, items, found):
                    return
                is_first = await _save(conn, person, object_type, cursor, found.cursor)
                if not is_first:
                    raise Rollback
            if not is_first:
                return  # Another worker was faster, and has told the items.
            cursor = found.cursor
            if not found.has_more:
                return

    async def _tell(
        self, conn: AsyncConnection, object_type: str, items: Sequence[Item], found: Polled
    ) -> bool:
        """Whether that is settled. If not, ask again later from the same place."""
        edits = [event["data"]["source"].get("editId") for event in found.events]
        made_by = await _made_by(conn, [edit for edit in edits if edit])
        for event, edit in zip(found.events, edits, strict=True):
            age = datetime.now(UTC) - datetime.fromisoformat(event["timestamp"])
            if edit and edit not in made_by and age < SETTLED:
                return False
        own = await _conversations(conn, [item.id for item in items])
        for event, edit in zip(found.events, edits, strict=True):
            for item in items:
                is_its = str(event["data"]["key"]) == item.about_key
                if is_its and made_by.get(edit) not in own[item.id]:
                    text = _what_happened(object_type, event["data"])
                    await self._notify(conn, item, text, event["eventId"])
        if found.truncated:
            for item in items:
                text = (
                    f"Loom cannot say any more what happened to {words(object_type)} "
                    f"{item.about_key} in the meantime. It may have changed."
                )
                await self._notify(conn, item, text, f"missed until {found.cursor}")
        return True

    async def _notify(self, conn: AsyncConnection, item: Item, text: str, key: str) -> None:
        try:
            await self.work.notify(text, item.owner, conn=conn, number=item.number, key=key)
        except Refused:
            pass  # It was closed in the meantime.


def _by_type(items: Sequence[Item], types: Sequence[str]) -> dict[str, list[Item]]:
    """The items about something that Loom has, by its type there."""
    found = defaultdict(list)
    for item in items:
        if object_type := type_of(item.about_kind, types):
            found[object_type].append(item)
    return found


def type_of(kind: str, types: Sequence[str]) -> str | None:
    """Loom's name for this kind of record. A ticket is a SupportTicket if nothing else is one."""
    kind = words(kind)
    exact = [one for one in types if words(one) == kind]
    close = [one for one in types if words(one).endswith(f" {kind}")]
    if exact:
        return exact[0]
    return close[0] if len(close) == 1 else None


async def _types(client: Client) -> list[str]:
    listed = await client.request(LIST, PaginatedRequestParams())
    for event in listed.events:
        if event["name"] == EVENT:
            return event["inputSchema"]["properties"]["objectType"]["enum"]
    raise NotOffered


async def ask_what_changed(
    client: Client, object_type: str, keys: list[str], cursor: str | None
) -> Polled:
    arguments = {"objectType": object_type, "keys": keys}
    return await client.request(POLL, PollParams(arguments=arguments, cursor=cursor))


async def _is_key(client: Client, object_type: str, key: str) -> bool:
    try:
        await ask_what_changed(client, object_type, [key], None)
    except MCPError as error:
        if error.error.code != INVALID_PARAMS:
            raise
        return False
    return True


async def _save(
    conn: AsyncConnection, person: str, object_type: str, before: str | None, cursor: str
) -> bool:
    """Whether nobody else did in the meantime."""
    if before == cursor:
        return True
    if before is None:
        cur = await conn.execute(
            "insert into loom_places (person, object_type, cursor) values (%s, %s, %s) "
            "on conflict do nothing",
            (person, object_type, cursor),
        )
    else:
        cur = await conn.execute(
            "update loom_places set cursor = %s "
            "where person = %s and object_type = %s and cursor = %s",
            (cursor, person, object_type, before),
        )
    return cur.rowcount == 1


async def _made_by(conn: AsyncConnection, edits: Sequence[str]) -> dict[str | None, UUID]:
    """The conversation in which each of these changes was made, if an agent made it."""
    cur = await conn.execute(
        "select e.edit_id, coalesce(asker.thread_id, r.thread_id) as thread_id "
        "from loom_edits e join runs r on r.id = e.run_id "
        "left join runs asker on asker.id = r.asked_by where e.edit_id = any(%s)",
        (list(edits),),
    )
    return {row["edit_id"]: row["thread_id"] for row in await cur.fetchall()}


async def _conversations(conn: AsyncConnection, items: Sequence[UUID]) -> dict[UUID, set[UUID]]:
    """Those that worked on each of these items."""
    found = defaultdict(set)
    cur = await conn.execute(
        "select e.item_id, coalesce(asker.thread_id, r.thread_id) as thread_id "
        "from work_events e join runs r on r.id = e.run_id "
        "left join runs asker on asker.id = r.asked_by where e.item_id = any(%(items)s) "
        "union select i.id, r.thread_id from work_items i join runs r on r.id = i.woken_by "
        "where i.id = any(%(items)s)",
        {"items": list(items)},
    )
    for row in await cur.fetchall():
        found[row["item_id"]].add(row["thread_id"])
    return found


def _what_happened(object_type: str, data: dict[str, Any]) -> str:
    record = f"{words(object_type)} {data['key']}".capitalize()
    if data["change"] == "created":
        return f"{record} is in Loom now."
    if data["change"] == "removed":
        return f"{record} is not in Loom any more, or its owner may not see it now."
    names = [words(name) for name in data["properties"]]
    shown = ", ".join(names[:MOST_NAMES])
    if more := len(names) - MOST_NAMES:
        shown += f" and {more} more" if more > 0 else ""
    return f"{record} changed in Loom: {shown}."
