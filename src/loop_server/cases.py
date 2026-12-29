"""The tests that people can read, change and run in the web application.

Those of loop itself come with the server, as files in evals/. That folder can only be read, so what
is changed in the application is kept in the database, and counts in place of the file with the same
name. Agents that people made have all their tests in the database.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool
from pydantic import ValidationError

from loop_server.custom import CustomAgent, Refused
from loop_server.db import clean
from loop_server.evals import Case, kind_of, load, misfit

NAME = r"[a-z0-9][a-z0-9_-]*(/[a-z0-9][a-z0-9_-]*){0,3}"
MAX_NAME = 80
# Of one agent.
MAX_CASES = 200


@dataclass(frozen=True)
class Stored:
    name: str
    case: Case
    # Whether there is a file with this name, that counts again once the change is undone.
    is_shipped: bool = False
    changed_by: str | None = None
    changed_at: datetime | None = None


class Cases:
    def __init__(self, pool: AsyncConnectionPool, folder: Path) -> None:
        self.pool = pool
        self.folder = folder

    async def all(self, agent: UUID | None) -> dict[str, Stored]:
        """agent: None for those of loop itself. Raises BadCase if a file is not one."""
        shipped = self._shipped() if agent is None else {}
        found = {name: Stored(name, case, True) for name, case in shipped.items()}
        for row in await self._rows(agent):
            name = row["name"]
            found.pop(name, None)
            if row["body"] is not None:
                case = Case.model_validate(row["body"])
                found[name] = Stored(
                    name, case, name in shipped, row["changed_by"], row["changed_at"]
                )
        return dict(sorted(found.items()))

    async def removed(self) -> list[str]:
        """The shipped tests of loop that somebody took out."""
        shipped = self._shipped()
        return [
            row["name"]
            for row in await self._rows(None)
            if row["body"] is None and row["name"] in shipped
        ]

    def _shipped(self) -> dict[str, Case]:
        return load(self.folder)

    async def _rows(self, agent: UUID | None) -> list[dict[str, Any]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select name, body, changed_by, changed_at from eval_cases "
                "where agent_id is not distinct from %s order by name",
                (agent,),
            )
            return await cur.fetchall()

    async def save(
        self, agent: CustomAgent | None, name: str, body: str, person: str, was: str = ""
    ) -> str:
        """body: the test as JSON. was: its name until now, if it had one. Raises Refused."""
        name = name.strip().lower()
        if not re.fullmatch(NAME, name) or len(name) > MAX_NAME:
            raise Refused(
                "Give it a short name of small letters, digits and dashes, such as "
                "refund-too-late. A / puts it in a group."
            )
        case = read(body)
        if agent and (problem := misfit(case, kind_of(agent))):
            raise Refused(problem)
        id = agent.id if agent else None
        there = await self.all(id)
        if name != was and name in there:
            raise Refused(f"There is a test {name} already.")
        if was and was not in there:
            raise Refused(f"Somebody removed or renamed {was} in the meantime.")
        if not was and len(there) >= MAX_CASES:
            raise Refused(f"One agent can have {MAX_CASES} tests.")
        await self._put(id, name, case.model_dump(mode="json", exclude_defaults=True), person)
        if was and was != name:
            await self.remove(agent, was, person)
        return name

    async def remove(self, agent: CustomAgent | None, name: str, person: str) -> None:
        if agent is None and name in self._shipped():
            # The file stays, so something has to say that it does not count.
            return await self._put(None, name, None, person)
        await self.restore(agent, name)

    async def restore(self, agent: CustomAgent | None, name: str) -> None:
        """Forget what was changed in the application. If there is a file, that one counts again."""
        async with self.pool.connection() as conn:
            await conn.execute(
                "delete from eval_cases where agent_id is not distinct from %s and name = %s",
                (agent.id if agent else None, name),
            )

    async def _put(
        self, agent: UUID | None, name: str, body: dict[str, Any] | None, person: str
    ) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "insert into eval_cases (id, agent_id, name, body, changed_by) "
                "values (%s, %s, %s, %s, %s) on conflict (agent_id, name) do update "
                "set body = excluded.body, changed_by = excluded.changed_by, changed_at = now()",
                (uuid4(), agent, name, Jsonb(body) if body is not None else None, person),
            )


def read(body: str) -> Case:
    """A test from the application. Raises Refused, in words for whoever filled it in."""
    try:
        return Case.model_validate_json(clean(body.replace("\\u0000", "")))
    except ValidationError as error:
        raise Refused(" ".join(_told(error))) from None


def _told(error: ValidationError) -> Iterable[str]:
    for one in error.errors()[:3]:
        where = " ".join(str(part + 1 if isinstance(part, int) else part) for part in one["loc"])
        text = one["msg"].removeprefix("Value error, ")
        text = text[:1].upper() + text[1:]
        yield f"{where.replace('_', ' ').capitalize()}: {text}." if where else f"{text}."
