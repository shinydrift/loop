"""Answers that somebody was not happy with, and how one becomes a test.

Whoever can see a conversation can mark an answer in it. Admins see all that is marked, as they can
read every conversation, and everyone else what they marked themselves.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from psycopg.rows import class_row
from psycopg_pool import AsyncConnectionPool

from loop_server import email, memory, pulls
from loop_server.custom import PREFIX, CustomAgents, Refused
from loop_server.db import Run, clean, columns
from loop_server.evals import input_of
from loop_server.traces import without_sender

MOST_LISTED = 50
MAX_NOTE = 1_000
# Of the messages before it, that a test repeats.
MAX_TURNS = 10
MAX_CHARACTERS = 2_000


@dataclass(frozen=True)
class BadAnswer:
    id: UUID
    run_id: UUID
    thread_id: UUID
    marked_by: str
    note: str
    marked_at: datetime
    # The name of the agent now, or None for loop itself.
    agent: str | None
    agent_id: UUID | None


@dataclass(frozen=True)
class Draft:
    """A test that is made from an answer."""

    agent: str | None
    # As in the files.
    case: dict[str, Any]


class BadAnswers:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool
        self.agents = CustomAgents(pool)

    async def mark(self, run: UUID, person: str, note: str) -> UUID:
        """The run has to be one that this person can see. Raises Refused."""
        note = clean(note).strip()
        if not note or len(note) > MAX_NOTE:
            raise Refused(f"Say what was wrong, in up to {MAX_NOTE} characters.")
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "insert into bad_answers (id, run_id, marked_by, note) "
                "select %s, id, %s, %s from runs where id = %s and finished_at is not null "
                "on conflict (run_id, marked_by) do update "
                "set note = excluded.note, marked_at = now(), settled_at = null returning id",
                (uuid4(), person, note, run),
            )
            row = await cur.fetchone()
        if row is None:
            raise Refused("There is no answer yet.")
        return row["id"]

    async def open(self, person: str, sees_all: bool) -> list[BadAnswer]:
        """Those that nobody dealt with yet, the newest first."""
        return await self._find("(%s or b.marked_by = %s)", (sees_all, person))

    async def one(self, id: UUID, person: str, sees_all: bool) -> BadAnswer:
        """Raises Refused."""
        found = await self._find("(%s or b.marked_by = %s) and b.id = %s", (sees_all, person, id))
        if not found:
            raise Refused("There is no such answer.")
        return found[0]

    async def marked(self, person: str, thread: UUID) -> dict[UUID, str]:
        """What this person said about the answers in a conversation, by run."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "select b.run_id, b.note from bad_answers b join runs r on r.id = b.run_id "
                "where b.marked_by = %s and r.thread_id = %s",
                (person, thread),
            )
            return {row["run_id"]: row["note"] for row in await cur.fetchall()}

    async def _find(self, only: str, values: tuple) -> list[BadAnswer]:
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(BadAnswer))
            await cur.execute(
                "select b.id, b.run_id, r.thread_id, b.marked_by, b.note, b.marked_at, "
                "a.name as agent, a.id as agent_id from bad_answers b "
                "join runs r on r.id = b.run_id "
                f"left join custom_agent_versions v on r.agent = '{PREFIX}' || v.id "
                "left join custom_agents a on a.id = v.agent_id "
                f"where b.settled_at is null and {only} "
                f"order by b.marked_at desc limit {MOST_LISTED}",
                values,
            )
            return await cur.fetchall()

    async def settle(self, id: UUID) -> None:
        async with self.pool.connection() as conn:
            await conn.execute("update bad_answers set settled_at = now() where id = %s", (id,))

    async def draft(self, bad: BadAnswer) -> Draft:
        """Raises Refused if there is nothing left to make a test of."""
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=class_row(Run))
            await cur.execute(
                f"select {columns(Run, 'r.')} from runs r where r.id = %s", (bad.run_id,)
            )
            run = await cur.fetchone()
            cur = await conn.execute(
                "select draft, skip_reason from emails where run_id = %s", (run.id,)
            )
            mail = await cur.fetchone()
            cur = await conn.execute("select 1 from pull_requests where run_id = %s", (run.id,))
            is_pull = await cur.fetchone() is not None
            cur = await conn.execute(
                "select message, output from runs where thread_id = %s and seq < %s "
                "and coalesce(purpose, '') = '' and message <> '' order by seq desc limit %s",
                (run.thread_id, run.seq, MAX_TURNS),
            )
            before = (await cur.fetchall())[::-1]
        if not run.message:
            raise Refused("This conversation was deleted, as it is old.")
        kind = email.AGENT if mail else pulls.AGENT if is_pull else None
        case: dict[str, Any] = {"why": bad.note}
        if kind or run.agent == memory.LEARNER:
            case |= input_of(kind or run.agent, run.message)
        else:
            case["message"] = _with_before(run.message, before)
            if bad.agent is None and run.requested_by:
                case["role"] = await self.agents.roles.of(run.requested_by)
        got = (mail["draft"] or mail["skip_reason"]) if mail else run.output
        case["got"] = got or run.error or ""
        # Until somebody says what a good answer is, it may at least not be bad in the same way.
        wrong = " ".join(bad.note.split())
        return Draft(
            bad.agent, {**case, "expect": {"must": [f"Does not repeat this mistake: {wrong}"]}}
        )


def _with_before(message: str, before: list[dict[str, Any]]) -> str:
    """As the agent gets a conversation that goes on in a new part. See worker.py."""
    if not before:
        return message
    lines = []
    for turn in before:
        lines.append(f"Person: {without_sender(turn['message'])[:MAX_CHARACTERS]}")
        lines.append(f"You: {(turn['output'] or '(no answer)')[:MAX_CHARACTERS]}")
    return f"Earlier in this conversation:\n{'\n'.join(lines)}\n\nNow:\n{message}"
